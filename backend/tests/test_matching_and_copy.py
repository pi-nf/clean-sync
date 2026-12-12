import os
import errno
import shutil
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest
from fastapi.testclient import TestClient

import database
import scanner
import gdrive
import main
from conftest import write_media_file


# ----------------- Matching Strictness Modes ----------------- #

def test_md5_mode_returns_none_when_hashes_are_null_no_fallback(isolated_env):
    backup_dir = isolated_env["backup_dir"]
    local_file = backup_dir / "IMG_0001.JPG"
    md5_val = write_media_file(local_file, b"photo-bytes-1")

    # Insert local & gdrive records with NULL md5
    database.upsert_local_file(
        rel_path="IMG_0001.JPG",
        abs_path=str(local_file),
        filename="IMG_0001.JPG",
        file_size=local_file.stat().st_size,
        mtime=local_file.stat().st_mtime,
        md5=None,
        root_dir=str(backup_dir),
    )
    database.upsert_gdrive_file(
        id="gd_file_1",
        name="IMG_0001.JPG",
        size=local_file.stat().st_size,
        md5_checksum=None,
        mime_type="image/jpeg",
        parent_id="folder_1",
        web_view_link="https://drive.google.com/file/d/gd_file_1/view",
        modified_time="2026-01-01T00:00:00Z",
    )

    # filename_only matches
    assert database.find_local_match("img_0001.jpg", local_file.stat().st_size, md5=None, matching_mode="filename_only") is not None
    assert database.find_gdrive_match("img_0001.jpg", local_file.stat().st_size, md5=None, matching_mode="filename_only") is not None

    # md5 mode MUST return None when query md5 is None OR stored md5 is NULL (never falls back to filename_only)
    assert database.find_local_match("IMG_0001.JPG", local_file.stat().st_size, md5=None, matching_mode="md5") is None
    assert database.find_local_match("IMG_0001.JPG", local_file.stat().st_size, md5=md5_val, matching_mode="md5") is None
    assert database.find_gdrive_match("IMG_0001.JPG", local_file.stat().st_size, md5=None, matching_mode="md5") is None
    assert database.find_gdrive_match("IMG_0001.JPG", local_file.stat().st_size, md5=md5_val, matching_mode="md5") is None

    # Once MD5 is stored, md5 mode matches
    database.update_local_file_md5(str(local_file), md5_val)
    database.upsert_gdrive_file(
        id="gd_file_1",
        name="IMG_0001.JPG",
        size=local_file.stat().st_size,
        md5_checksum=md5_val,
        mime_type="image/jpeg",
        parent_id="folder_1",
        web_view_link="https://drive.google.com/file/d/gd_file_1/view",
        modified_time="2026-01-01T00:00:00Z",
    )
    assert database.find_local_match("OTHER_NAME.JPG", 123, md5=md5_val, matching_mode="md5") is not None
    assert database.find_gdrive_match("OTHER_NAME.JPG", 123, md5=md5_val, matching_mode="md5") is not None


# ----------------- Local Copy Safety ----------------- #

def test_copy_skips_identical_and_avoids_overwrite_on_collision(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    # 1. Identical existing file on backup
    card_same = card_dir / "DCIM" / "100EOSR5" / "SAME.JPG"
    dst_same = backup_dir / "DCIM" / "100EOSR5" / "SAME.JPG"
    same_bytes = b"IDENTICAL_CONTENT" * 100
    write_media_file(card_same, same_bytes)
    write_media_file(dst_same, same_bytes)

    # 2. Differing existing file on backup (collision)
    card_diff = card_dir / "DCIM" / "100EOSR5" / "DIFF.JPG"
    dst_diff = backup_dir / "DCIM" / "100EOSR5" / "DIFF.JPG"
    write_media_file(card_diff, b"CARD_VERSION_DATA" * 100)
    write_media_file(dst_diff, b"EXISTING_BACKUP_DATA" * 100)
    original_backup_bytes = dst_diff.read_bytes()

    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    # Save card rows as MISSING locally so copy_files_to_local processes both
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/SAME.JPG",
            "filename": "SAME.JPG",
            "file_size": card_same.stat().st_size,
            "extension": ".JPG",
            "mtime": card_same.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/DIFF.JPG",
            "filename": "DIFF.JPG",
            "file_size": card_diff.stat().st_size,
            "extension": ".JPG",
            "mtime": card_diff.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
    ], card_path=str(card_dir))

    res = scanner.copy_files_to_local(str(card_dir), str(backup_dir))
    assert res["copied_count"] == 2
    assert res["skipped_identical_count"] == 1
    assert res["collisions_count"] == 1
    assert res["errors"] == []

    # Original differing backup file MUST NOT be overwritten
    assert dst_diff.read_bytes() == original_backup_bytes

    # Collision-safe sibling _1 MUST exist with card's bytes
    sibling = backup_dir / "DCIM" / "100EOSR5" / "DIFF_1.JPG"
    assert sibling.is_file()
    assert sibling.read_bytes() == card_diff.read_bytes()


def test_copy_cleans_up_part_file_on_failure(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    card_file = card_dir / "DCIM" / "100EOSR5" / "FAIL.JPG"
    write_media_file(card_file, b"FAIL_TEST_BYTES" * 100)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/FAIL.JPG",
            "filename": "FAIL.JPG",
            "file_size": card_file.stat().st_size,
            "extension": ".JPG",
            "mtime": card_file.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
    ], card_path=str(card_dir))

    # Simulate failure right before atomic promotion
    def _boom(*args, **kwargs):
        raise OSError("Simulated disk full during promotion")

    monkeypatch.setattr(os, "replace", _boom)

    res = scanner.copy_files_to_local(str(card_dir), str(backup_dir))
    assert res["copied_count"] == 0
    assert len(res["errors"]) == 1

    # No .part files should remain anywhere in backup_dir
    remaining_parts = list(backup_dir.rglob("*.part"))
    assert remaining_parts == []
    assert not (backup_dir / "DCIM" / "100EOSR5" / "FAIL.JPG").exists()


# ----------------- Copy / Upload Selection Rules ----------------- #

def test_copy_and_upload_empty_files_list_returns_400(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    monkeypatch.setattr(main, "get_auth_status", lambda: {"authenticated": True})

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    r_copy = client.post("/api/actions/copy-to-local", json={"files": []}, headers=headers)
    assert r_copy.status_code == 400

    r_upload = client.post("/api/actions/upload-to-gdrive", json={"files": []}, headers=headers)
    assert r_upload.status_code == 400


def test_explicit_unmatched_selection_does_not_widen_to_all_or_other_cards(isolated_env, monkeypatch):
    card_a = isolated_env["card_dir"]
    card_b = isolated_env["tmp_path"] / "card_b"
    card_b.mkdir()
    backup_dir = isolated_env["backup_dir"]

    f_a = card_a / "DCIM" / "100EOSR5" / "A.JPG"
    f_b = card_b / "DCIM" / "100EOSR5" / "B.JPG"
    write_media_file(f_a, b"CARD_A_DATA" * 100)
    write_media_file(f_b, b"CARD_B_DATA" * 100)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_a),
            "rel_path": "DCIM/100EOSR5/A.JPG",
            "filename": "A.JPG",
            "file_size": f_a.stat().st_size,
            "extension": ".JPG",
            "mtime": f_a.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        }
    ], card_path=str(card_a))
    database.save_card_scan_results([
        {
            "card_path": str(card_b),
            "rel_path": "DCIM/100EOSR5/B.JPG",
            "filename": "B.JPG",
            "file_size": f_b.stat().st_size,
            "extension": ".JPG",
            "mtime": f_b.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        }
    ], card_path=str(card_b))

    # Requesting a file from card_b while card_a is active MUST NOT copy A.JPG or B.JPG
    res_copy = scanner.copy_files_to_local(str(card_a), str(backup_dir), files_to_copy=["DCIM/100EOSR5/B.JPG"])
    assert res_copy["copied_count"] == 0
    assert res_copy["total_files"] == 0
    assert len(res_copy["errors"]) == 1
    assert not (backup_dir / "DCIM" / "100EOSR5" / "A.JPG").exists()

    # Same for upload_files_to_gdrive: explicit unmatched selection does not widen
    fake_creds = MagicMock(expired=False, refresh_token=None, token="fake-token")
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: fake_creds)
    monkeypatch.setattr(gdrive, "build", lambda *a, **kw: MagicMock())
    database.set_gdrive_folder_ids(["folder_123"])

    res_up = gdrive.upload_files_to_gdrive(files_to_upload=["DCIM/100EOSR5/DOES_NOT_EXIST.JPG"], card_path=str(card_a))
    assert res_up["uploaded_count"] == 0
    assert res_up["total_files"] == 0
    assert len(res_up["errors"]) == 1


# ----------------- Low-Space / Disk-Full Local Copy Handling ----------------- #

def _dir_bytes(path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return total


def test_copy_warns_and_copies_until_full_skipping_oversized_files(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    small_1 = card_dir / "DCIM" / "100EOSR5" / "SMALL_1.JPG"
    huge = card_dir / "DCIM" / "100EOSR5" / "HUGE.MP4"
    small_2 = card_dir / "DCIM" / "100EOSR5" / "SMALL_2.JPG"

    write_media_file(small_1, b"A" * 1200)
    write_media_file(huge, b"B" * 5000)
    write_media_file(small_2, b"C" * 1200)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/SMALL_1.JPG",
            "filename": "SMALL_1.JPG",
            "file_size": small_1.stat().st_size,
            "extension": ".JPG",
            "mtime": small_1.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/HUGE.MP4",
            "filename": "HUGE.MP4",
            "file_size": huge.stat().st_size,
            "extension": ".MP4",
            "mtime": huge.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/SMALL_2.JPG",
            "filename": "SMALL_2.JPG",
            "file_size": small_2.stat().st_size,
            "extension": ".JPG",
            "mtime": small_2.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
    ], card_path=str(card_dir))

    initial_free = 3000
    orig_disk_usage = shutil.disk_usage

    def _mock_disk_usage(path):
        if os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(os.path.abspath(str(backup_dir))):
            used = _dir_bytes(backup_dir)
            free = max(0, initial_free - used)
            return SimpleNamespace(total=10_000, used=10_000 - free, free=free)
        return orig_disk_usage(path)

    monkeypatch.setattr(shutil, "disk_usage", _mock_disk_usage)

    res = scanner.copy_files_to_local(str(card_dir), str(backup_dir))
    assert res["copied_count"] == 2
    assert res["disk_full"] is True
    assert res["skipped_no_space_count"] == 1
    assert len(res["errors"]) == 1
    assert "ran out of space" in res["errors"][0]

    assert (backup_dir / "DCIM" / "100EOSR5" / "SMALL_1.JPG").is_file()
    assert not (backup_dir / "DCIM" / "100EOSR5" / "HUGE.MP4").exists()
    assert (backup_dir / "DCIM" / "100EOSR5" / "SMALL_2.JPG").is_file()
    assert list(backup_dir.rglob("*.part")) == []


def test_copy_stops_early_when_no_remaining_files_fit(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    f1 = card_dir / "DCIM" / "100EOSR5" / "CLIP_1.MOV"
    f2 = card_dir / "DCIM" / "100EOSR5" / "CLIP_2.MOV"
    write_media_file(f1, b"X" * 2000)
    write_media_file(f2, b"Y" * 2000)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/CLIP_1.MOV",
            "filename": "CLIP_1.MOV",
            "file_size": f1.stat().st_size,
            "extension": ".MOV",
            "mtime": f1.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/CLIP_2.MOV",
            "filename": "CLIP_2.MOV",
            "file_size": f2.stat().st_size,
            "extension": ".MOV",
            "mtime": f2.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
    ], card_path=str(card_dir))

    orig_disk_usage = shutil.disk_usage

    def _mock_disk_usage(path):
        if os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(os.path.abspath(str(backup_dir))):
            return SimpleNamespace(total=10_000, used=9_900, free=100)
        return orig_disk_usage(path)

    monkeypatch.setattr(shutil, "disk_usage", _mock_disk_usage)

    res = scanner.copy_files_to_local(str(card_dir), str(backup_dir))
    assert res["copied_count"] == 0
    assert res["disk_full"] is True
    assert res["skipped_no_space_count"] == 2
    assert len(res["errors"]) == 1
    assert "ran out of space" in res["errors"][0]
    assert list(backup_dir.rglob("*.part")) == []


def test_copy_handles_enospc_mid_write_cleanly(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    f1 = card_dir / "DCIM" / "100EOSR5" / "MIDWRITE_1.JPG"
    f2 = card_dir / "DCIM" / "100EOSR5" / "MIDWRITE_2.JPG"
    write_media_file(f1, b"M" * 1000)
    write_media_file(f2, b"N" * 1000)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/MIDWRITE_1.JPG",
            "filename": "MIDWRITE_1.JPG",
            "file_size": f1.stat().st_size,
            "extension": ".JPG",
            "mtime": f1.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/MIDWRITE_2.JPG",
            "filename": "MIDWRITE_2.JPG",
            "file_size": f2.stat().st_size,
            "extension": ".JPG",
            "mtime": f2.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
    ], card_path=str(card_dir))

    orig_disk_usage = shutil.disk_usage
    orig_replace = os.replace
    enospc_hit = {"value": False}

    def _mock_replace(src, dst):
        if str(src).endswith(".part"):
            enospc_hit["value"] = True
            raise OSError(errno.ENOSPC, "No space left on device")
        return orig_replace(src, dst)

    def _mock_disk_usage(path):
        if os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(os.path.abspath(str(backup_dir))):
            free = 0 if enospc_hit["value"] else 5000
            return SimpleNamespace(total=10_000, used=10_000 - free, free=free)
        return orig_disk_usage(path)

    monkeypatch.setattr(os, "replace", _mock_replace)
    monkeypatch.setattr(shutil, "disk_usage", _mock_disk_usage)

    res = scanner.copy_files_to_local(str(card_dir), str(backup_dir))
    assert res["copied_count"] == 0
    assert res["disk_full"] is True
    assert res["skipped_no_space_count"] == 2
    assert len(res["errors"]) == 1
    assert "ran out of space" in res["errors"][0]
    assert list(backup_dir.rglob("*.part")) == []


def test_local_save_storage_endpoint_and_summary_include_free_space(isolated_env):
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_local_save_path(str(backup_dir))

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}

    r_summary = client.get("/api/summary", headers=headers)
    assert r_summary.status_code == 200
    summary_storage = r_summary.json().get("local_save_storage")
    assert summary_storage is not None
    assert summary_storage["path"] == str(backup_dir)
    assert summary_storage["free_bytes"] > 0
    assert summary_storage["total_bytes"] >= summary_storage["free_bytes"]

    r_storage = client.get("/api/local-save-storage", headers=headers)
    assert r_storage.status_code == 200
    storage = r_storage.json().get("storage")
    assert storage is not None
    assert storage["path"] == str(backup_dir)
    assert storage["free_bytes"] > 0
    assert storage["total_bytes"] >= storage["free_bytes"]


def test_copy_speed_does_not_drop_to_zero_during_inter_file_verification_pause(isolated_env, monkeypatch):
    import time

    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    f1 = card_dir / "DCIM" / "100EOSR5" / "CLIP_0001.MOV"
    f2 = card_dir / "DCIM" / "100EOSR5" / "CLIP_0002.MOV"
    payload_1 = os.urandom(6 * 1024 * 1024)
    payload_2 = os.urandom(6 * 1024 * 1024)
    write_media_file(f1, payload_1)
    write_media_file(f2, payload_2)

    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/CLIP_0001.MOV",
            "filename": "CLIP_0001.MOV",
            "file_size": f1.stat().st_size,
            "extension": ".MOV",
            "mtime": f1.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/CLIP_0002.MOV",
            "filename": "CLIP_0002.MOV",
            "file_size": f2.stat().st_size,
            "extension": ".MOV",
            "mtime": f2.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        },
    ], card_path=str(card_dir))

    real_time = time.time
    real_compute_md5 = scanner.compute_file_md5
    clock_offset = [0.0]

    monkeypatch.setattr(scanner.time, "time", lambda: real_time() + clock_offset[0])

    def _slow_verify_md5(filepath, cancel_event=None):
        # Simulate slow read-back MD5 + fsync verification (> old 3s window and > 0.4s ticker)
        if str(filepath).endswith(".part"):
            clock_offset[0] += 5.0
            time.sleep(0.55)
        return real_compute_md5(filepath, cancel_event=cancel_event)

    monkeypatch.setattr(scanner, "compute_file_md5", _slow_verify_md5)

    events = []
    res = scanner.copy_files_to_local(
        str(card_dir),
        str(backup_dir),
        progress_callback=events.append,
    )

    assert res["copied_count"] == 2
    assert res["errors"] == []

    copy_events = [e for e in events if e.get("type") == "copy_progress"]
    assert len(copy_events) >= 4

    verifying_events = [
        e for e in copy_events if str(e.get("current_file", "")).startswith("Verifying ")
    ]
    assert len(verifying_events) == 2
    assert all(e["speed_mb_s"] > 0 for e in verifying_events)

    non_zero_byte_events = [e for e in copy_events if (e.get("copied_bytes") or 0) > 0]
    assert len(non_zero_byte_events) >= 4
    assert all(e["speed_mb_s"] > 0 for e in non_zero_byte_events)

