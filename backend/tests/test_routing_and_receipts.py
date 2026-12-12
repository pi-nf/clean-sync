import csv
import os
from unittest.mock import patch

from fastapi.testclient import TestClient

import camera_routing
import database
import main
import receipts
import scanner
import taskbar_progress
from tests.conftest import write_media_file


def test_camera_routing_sanitization_and_brand_fallback(isolated_env):
    assert camera_routing.sanitize_route_segment('CON') == "_CON"
    assert camera_routing.sanitize_route_segment('Osmo:Nano/Test*?') == "Osmo_Nano_Test_"
    assert camera_routing.sanitize_route_segment("...") == ""

    dji_card = isolated_env["tmp_path"] / "dji_mock"
    (dji_card / "DCIM" / "DJI_001").mkdir(parents=True)
    with patch("camera_routing.get_drive_info", return_value={"label": "External Card"}):
        assert camera_routing.resolve_camera_route_name(str(dji_card)) == "DJI_Camera"

    sony_card = isolated_env["tmp_path"] / "sony_mock"
    (sony_card / "PRIVATE" / "M4ROOT" / "CLIP").mkdir(parents=True)
    with patch("camera_routing.get_drive_info", return_value={"label": ""}):
        assert camera_routing.resolve_camera_route_name(str(sony_card)) == "Sony_Camera"

    with patch("camera_routing.get_drive_info", return_value={"label": "OsmoNano"}):
        assert camera_routing.resolve_camera_route_name(str(dji_card)) == "OsmoNano"


def test_routed_local_copy_creates_subfolder_and_csv_receipt(isolated_env, monkeypatch):
    monkeypatch.setenv("CLEANSYNC_DATA_DIR", str(isolated_env["tmp_path"] / "app_data"))

    card_dir = isolated_env["tmp_path"] / "camera_card"
    media_rel = "DCIM/DJI_001/DJI_0001.MP4"
    write_media_file(card_dir / media_rel, b"camera-video-payload-123456")

    local_dir = isolated_env["tmp_path"] / "local_backup_routed"
    local_dir.mkdir(exist_ok=True)

    database.set_local_backup_paths([str(local_dir)])
    database.set_local_save_path(str(local_dir))
    database.set_setting("cfx_path", str(card_dir))
    database.set_setting("per_camera_routing", "true")

    with patch("camera_routing.get_drive_info", return_value={"label": "OsmoNano"}):
        scanner.scan_card_and_match(str(card_dir), matching_mode="md5", stage2_integrity=True)
        res = scanner.copy_files_to_local(str(card_dir), target_local_dir=str(local_dir))

    assert res["copied_count"] == 1
    routed_file = local_dir / "OsmoNano" / "DCIM" / "DJI_001" / "DJI_0001.MP4"
    assert routed_file.is_file()

    receipt_meta = res.get("receipt")
    assert receipt_meta is not None
    assert receipt_meta["row_count"] == 1
    assert os.path.isfile(receipt_meta["path"])
    assert receipt_meta["mirror_path"] and os.path.isfile(receipt_meta["mirror_path"])

    with open(receipt_meta["path"], "r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert rows[0]["filename"] == "DJI_0001.MP4"
    assert rows[0]["status"] == "copied"
    assert len(rows[0]["local_md5"]) == 32
    assert "OsmoNano" in rows[0]["local_path"]


def test_receipts_api_listing_download_and_traversal_guard(isolated_env, monkeypatch):
    monkeypatch.setenv("CLEANSYNC_DATA_DIR", str(isolated_env["tmp_path"] / "app_data"))
    meta = receipts.write_verification_receipt(
        action="smart_upload",
        source_path=str(isolated_env["tmp_path"] / "src"),
        source_label="OsmoNano",
        records=[{
            "filename": "CLIP01.MP4",
            "rel_path": "DCIM/CLIP01.MP4",
            "file_size": 4096,
            "local_path": "D:/Backups/OsmoNano/CLIP01.MP4",
            "local_md5": "d41d8cd98f00b204e9800998ecf8427e",
            "gdrive_id": "drv_123",
            "gdrive_md5": "d41d8cd98f00b204e9800998ecf8427e",
            "status": "dual_backed_up",
        }],
    )
    assert meta is not None

    headers = {"X-App-Token": isolated_env["token"]}
    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    list_resp = client.get("/api/receipts", headers=headers)
    assert list_resp.status_code == 200
    listed = list_resp.json()["receipts"]
    assert any(r["filename"] == meta["filename"] for r in listed)

    dl_resp = client.get(f"/api/receipts/{meta['filename']}", headers=headers)
    assert dl_resp.status_code == 200
    assert "CLIP01.MP4" in dl_resp.text
    assert "drv_123" in dl_resp.text

    bad_resp = client.get("/api/receipts/..%5C..%5Csettings.json", headers=headers)
    assert bad_resp.status_code == 400

    missing_resp = client.get("/api/receipts/does_not_exist.csv", headers=headers)
    assert missing_resp.status_code == 404


def test_status_reports_aggregate_transfer_percent_and_taskbar_noop(isolated_env):
    tb = taskbar_progress.TaskbarProgress()
    assert tb.set_progress(0, 50, 100) is False
    assert tb.clear(0) is False

    src_a = isolated_env["tmp_path"] / "src_a"
    src_b = isolated_env["tmp_path"] / "src_b"
    src_a.mkdir()
    src_b.mkdir()
    jid_a = main.make_job_id("copy", str(src_a))
    jid_b = main.make_job_id("smart_sync", str(src_b))

    assert main.job_manager.try_acquire("copy", "Copy A", target_path=str(src_a)) is True
    assert main.job_manager.try_acquire("smart_sync", "Smart B", target_path=str(src_b)) is True
    main.job_manager.update_progress({"percent": 40.0}, job_id=jid_a)
    main.job_manager.update_progress({"percent": 80.0}, job_id=jid_b)

    try:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        resp = client.get("/api/status", headers={"X-App-Token": isolated_env["token"]})
        assert resp.status_code == 200
        data = resp.json()
        assert data["has_active_transfers"] is True
        assert data["aggregate_percent"] == 60.0
    finally:
        main.job_manager.release(jid_a)
        main.job_manager.release(jid_b)
