import hashlib
import os
from pathlib import Path
from unittest.mock import patch

import database
import smart_sync
from tests.conftest import write_media_file


class _FakeDriveVerifier:
    """Configurable mock for GDriveLiveVerifier in isolated unit tests."""

    def __init__(self, records):
        # records: dict[drive_id, dict(size, md5, trashed, ownedByMe, error)]
        self.records = records
        self.fatal_error = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return None

    def get_fatal_error(self):
        return self.fatal_error

    def check_metadata_before_hash(self, file_id: str, expected_size: int):
        rec = self.records.get(file_id)
        if not rec:
            return None, f"Drive file {file_id} not found (404)"
        if rec.get("fatal"):
            self.fatal_error = rec["fatal"]
            return None, rec["fatal"]
        if rec.get("trashed"):
            return None, "In Trash"
        if rec.get("ownedByMe") is False:
            return None, "Not owned"
        if rec.get("error"):
            return None, rec["error"]
        if int(rec.get("size", -1)) != int(expected_size):
            return None, f"Size mismatch"
        return rec.get("md5"), None

    def verify_file(self, file_id: str, expected_size: int, expected_md5: str):
        remote_md5, err = self.check_metadata_before_hash(file_id, expected_size)
        if err or not remote_md5:
            return False, err
        if remote_md5.lower() != expected_md5.strip().lower():
            return False, "MD5 mismatch"
        return True, None


def test_evict_local_cache_requires_live_cloud_md5_and_respects_pins(isolated_env):
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_local_save_path(str(backup_dir))

    # Create 4 local files of ~2KB each
    f_verified = backup_dir / "DCIM" / "A_VERIFIED.MP4"
    f_pinned = backup_dir / "DCIM" / "B_PINNED.MP4"
    f_mismatch = backup_dir / "DCIM" / "C_MISMATCH.MP4"
    f_trashed = backup_dir / "DCIM" / "D_TRASHED.MP4"

    md5_v = write_media_file(f_verified, b"verified-" * 300)
    md5_p = write_media_file(f_pinned, b"pinned---" * 300)
    md5_m = write_media_file(f_mismatch, b"mismatch-" * 300)
    md5_t = write_media_file(f_trashed, b"trashed--" * 300)

    for idx, (fp, md5_val, did) in enumerate([
        (f_verified, md5_v, "drv_verified"),
        (f_pinned, md5_p, "drv_pinned"),
        (f_mismatch, md5_m, "drv_mismatch"),
        (f_trashed, md5_t, "drv_trashed"),
    ]):
        st = os.stat(fp)
        database.upsert_local_file(
            rel_path=f"DCIM/{fp.name}",
            abs_path=str(fp),
            filename=fp.name,
            file_size=st.st_size,
            mtime=1000.0 + idx,
            md5=md5_val,
            root_dir=str(backup_dir),
        )
        database.upsert_gdrive_file(
            id=did,
            name=fp.name,
            size=st.st_size,
            md5_checksum=md5_val,
            mime_type="video/mp4",
            parent_id="folder_1",
            web_view_link=f"https://drive.google.com/file/d/{did}",
            modified_time="2026-12-13T00:00:00Z",
        )

    fake_records = {
        "drv_verified": {"size": os.path.getsize(f_verified), "md5": md5_v},
        "drv_pinned": {"size": os.path.getsize(f_pinned), "md5": md5_p},
        "drv_mismatch": {"size": os.path.getsize(f_mismatch), "md5": "0" * 32},
        "drv_trashed": {"size": os.path.getsize(f_trashed), "md5": md5_t, "trashed": True},
    }

    smart_sync.pin_local_path(str(f_pinned))
    try:
        res = smart_sync.evict_cloud_verified_local_cache(
            target_local_dir=str(backup_dir),
            bytes_needed=50000,
            verifier_factory=lambda: _FakeDriveVerifier(fake_records),
        )
    finally:
        smart_sync.unpin_local_path(str(f_pinned))

    assert res["evicted_count"] == 1
    assert res["freed_bytes"] == len(b"verified-" * 300)
    assert not f_verified.exists()
    # Pinned, MD5-mismatched, and trashed files MUST remain intact
    assert f_pinned.exists()
    assert f_mismatch.exists()
    assert f_trashed.exists()


def test_smart_sync_cloud_verified_deletes_source_and_previews(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_local_save_path(str(backup_dir))

    vid_path = card_dir / "DCIM" / "DJI_001" / "DJI_0001.MP4"
    lrf_path = card_dir / "DCIM" / "DJI_001" / "DJI_0001.LRF"
    thm_path = card_dir / "MISC" / "THM" / "DJI_001" / "DJI_0001.THM"
    scr_path = card_dir / "MISC" / "THM" / "DJI_001" / "DJI_0001.SCR"

    vid_md5 = write_media_file(vid_path, b"osmo-video-" * 200)
    write_media_file(lrf_path, b"lrf-preview" * 120)
    write_media_file(thm_path, b"thm-preview" * 100)
    write_media_file(scr_path, b"scr-preview" * 100)

    drive_records = {}

    def fake_upload(files_to_upload=None, card_path=None, progress_callback=None, **kwargs):
        rows = database.get_card_files_list(card_path=card_path)
        uploaded = 0
        up_bytes = 0
        for r in rows:
            rel_norm = database.normalize_rel_path(r["rel_path"]).lower()
            if files_to_upload and rel_norm not in {database.normalize_rel_path(x).lower() for x in files_to_upload}:
                continue
            # Must read from local_path (already copied locally!)
            assert r["local_status"] == "MATCHED"
            assert r["local_path"] and os.path.isfile(r["local_path"])
            did = f"drv_{r['filename']}"
            drive_records[did] = {"size": r["file_size"], "md5": vid_md5}
            database.record_gdrive_upload_match(
                drive_id=did,
                name=r["filename"],
                size=r["file_size"],
                md5_checksum=vid_md5,
                mime_type="video/mp4",
                parent_id="folder_1",
                web_view_link=f"https://drive.google.com/file/d/{did}",
                modified_time="2026-12-13T00:00:00Z",
                rel_path=r["rel_path"],
                card_path=card_path,
                row_id=r["id"],
                card_md5=vid_md5,
            )
            uploaded += 1
            up_bytes += r["file_size"]
        return {"uploaded_count": uploaded, "total_files": uploaded, "uploaded_bytes": up_bytes, "errors": [], "cancelled": False}

    with patch.object(smart_sync, "get_auth_status", return_value={"authenticated": True}):
        res = smart_sync.run_smart_sync(
            card_path=str(card_dir),
            target_local_dir=str(backup_dir),
            delete_source_mode="cloud_verified",
            clean_lowres_previews=True,
            upload_fn=fake_upload,
            verifier_factory=lambda: _FakeDriveVerifier(drive_records),
        )

    assert res["copied_count"] == 1
    assert res["uploaded_count"] == 1
    assert res["source_deleted_count"] == 1
    assert res["previews_deleted_count"] == 3
    assert res["errors"] == []

    # Source video & previews deleted; local backup preserved
    assert not vid_path.exists()
    assert not lrf_path.exists()
    assert not thm_path.exists()
    assert not scr_path.exists()
    assert (backup_dir / "DCIM" / "DJI_001" / "DJI_0001.MP4").is_file()


def test_smart_sync_after_local_copy_deletes_immediately_and_pins_until_cloud(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_local_save_path(str(backup_dir))

    vid_path = card_dir / "DCIM" / "DJI_001" / "DJI_0002.MP4"
    lrf_path = card_dir / "DCIM" / "DJI_001" / "DJI_0002.LRF"
    vid_md5 = write_media_file(vid_path, b"immediate-free-" * 200)
    write_media_file(lrf_path, b"lrf-2" * 300)

    saw_card_deleted_before_upload = False
    saw_local_pinned_during_upload = False

    def fake_upload(files_to_upload=None, card_path=None, progress_callback=None, **kwargs):
        nonlocal saw_card_deleted_before_upload, saw_local_pinned_during_upload
        saw_card_deleted_before_upload = not vid_path.exists()
        local_copy = backup_dir / "DCIM" / "DJI_001" / "DJI_0002.MP4"
        saw_local_pinned_during_upload = smart_sync.is_local_path_pinned(str(local_copy))

        rows = database.get_card_files_list(card_path=card_path)
        for r in rows:
            did = "drv_0002"
            database.record_gdrive_upload_match(
                drive_id=did,
                name=r["filename"],
                size=r["file_size"],
                md5_checksum=vid_md5,
                mime_type="video/mp4",
                parent_id="folder_1",
                web_view_link=f"https://drive.google.com/file/d/{did}",
                modified_time="2026-12-13T00:00:00Z",
                rel_path=r["rel_path"],
                card_path=card_path,
                row_id=r["id"],
                card_md5=vid_md5,
            )
        return {"uploaded_count": 1, "total_files": 1, "uploaded_bytes": os.path.getsize(local_copy), "errors": [], "cancelled": False}

    with patch.object(smart_sync, "get_auth_status", return_value={"authenticated": True}):
        res = smart_sync.run_smart_sync(
            card_path=str(card_dir),
            target_local_dir=str(backup_dir),
            delete_source_mode="after_local_copy",
            clean_lowres_previews=True,
            upload_fn=fake_upload,
        )

    assert res["copied_count"] == 1
    assert res["source_deleted_count"] == 1
    assert res["previews_deleted_count"] == 1
    assert saw_card_deleted_before_upload is True
    assert saw_local_pinned_during_upload is True
    local_copy = backup_dir / "DCIM" / "DJI_001" / "DJI_0002.MP4"
    assert not smart_sync.is_local_path_pinned(str(local_copy))
    assert local_copy.is_file()
