import os
from typing import Dict, Any
try:
    from .database import (
        upsert_local_file,
        upsert_gdrive_file,
        clear_local_cache,
        clear_card_files_cache,
        get_connection,
        set_setting,
        set_local_backup_paths,
        set_gdrive_folder_ids
    )
except ImportError:
    from database import (
        upsert_local_file,
        upsert_gdrive_file,
        clear_local_cache,
        clear_card_files_cache,
        get_connection,
        set_setting,
        set_local_backup_paths,
        set_gdrive_folder_ids
    )

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MOCK_CFX_DIR = os.path.join(BASE_DIR, "mock_data", "cfx_card")
MOCK_LOCAL_DIR = os.path.join(BASE_DIR, "mock_data", "local_backup")

SAMPLE_FILES = [
    # Will be Fully Backed Up (in local + cloud)
    {"name": "_MG_1001.CR3", "size": 32 * 1024 * 1024, "type": "fully_backed_up"},
    {"name": "_MG_1002.CR3", "size": 34 * 1024 * 1024, "type": "fully_backed_up"},
    {"name": "_MG_1003.JPG", "size": 8 * 1024 * 1024, "type": "fully_backed_up"},
    {"name": "DSC05720.HIF", "size": 9 * 1024 * 1024, "type": "fully_backed_up"},
    {"name": "MVI_0001.MP4", "size": 128 * 1024 * 1024, "type": "fully_backed_up"},
    
    # Will be Local Only (in local, missing from cloud)
    {"name": "_MG_1004.CR3", "size": 31 * 1024 * 1024, "type": "local_only"},
    {"name": "_MG_1005.CR3", "size": 33 * 1024 * 1024, "type": "local_only"},
    {"name": "DSC05721.HIF", "size": 10 * 1024 * 1024, "type": "local_only"},
    {"name": "MVI_0002.MP4", "size": 95 * 1024 * 1024, "type": "local_only"},

    # Will be Cloud Only (in cloud, missing from local)
    {"name": "_MG_1006.CR3", "size": 35 * 1024 * 1024, "type": "cloud_only"},
    {"name": "_MG_1007.ARW", "size": 42 * 1024 * 1024, "type": "cloud_only"},
    {"name": "DSC0001.JPG", "size": 12 * 1024 * 1024, "type": "cloud_only"},
    {"name": "DSC05722.HIF", "size": 8 * 1024 * 1024, "type": "cloud_only"},

    # Will be New / Not Uploaded (missing from both)
    {"name": "_MG_1008.CR3", "size": 36 * 1024 * 1024, "type": "new"},
    {"name": "_MG_1009.CR3", "size": 30 * 1024 * 1024, "type": "new"},
    {"name": "MVI_0003.MOV", "size": 210 * 1024 * 1024, "type": "new"},
    {"name": "DSC0002.JPG", "size": 14 * 1024 * 1024, "type": "new"},
    {"name": "DSC05731.HIF", "size": 7 * 1024 * 1024, "type": "new"},
    {"name": "_MG_1010.CR3", "size": 33 * 1024 * 1024, "type": "new"}
]

def generate_mock_environment() -> Dict[str, Any]:
    """Generates mock CFexpress card with DCIM structure and pre-populates sample caches."""
    dcim_dir = os.path.join(MOCK_CFX_DIR, "DCIM", "100EOSR5")
    os.makedirs(dcim_dir, exist_ok=True)
    os.makedirs(MOCK_LOCAL_DIR, exist_ok=True)

    # Clear prior mock rows so repeated invocations stay idempotent
    clear_local_cache(keep_non_mock=True)
    clear_card_files_cache(MOCK_CFX_DIR)
    conn = get_connection()
    try:
        with conn:
            conn.execute("DELETE FROM gdrive_files_cache WHERE id LIKE 'gdrive_mock_id_%'")
    finally:
        conn.close()

    created_card_files = []

    for f_info in SAMPLE_FILES:
        fname = f_info["name"]
        fsize = f_info["size"]
        ftype = f_info["type"]

        # 1. Create sparse file on mock card
        card_file_path = os.path.join(dcim_dir, fname)
        with open(card_file_path, "wb") as f:
            header = f"MOCK CAMERA FILE {fname} TYPE={ftype}".encode("utf-8")
            f.write(header)
            if fsize > len(header):
                f.seek(fsize - 1)
                f.write(b"\0")
        
        stat = os.stat(card_file_path)
        created_card_files.append(card_file_path)

        # 2. If 'fully_backed_up' or 'local_only', also place in local backup dir
        if ftype in ("fully_backed_up", "local_only"):
            local_file_path = os.path.join(MOCK_LOCAL_DIR, "DCIM", "100EOSR5", fname)
            os.makedirs(os.path.dirname(local_file_path), exist_ok=True)
            with open(local_file_path, "wb") as f:
                f.write(header)
                if fsize > len(header):
                    f.seek(fsize - 1)
                    f.write(b"\0")
            rel_p = f"DCIM/100EOSR5/{fname}"
            upsert_local_file(rel_p, local_file_path, fname, fsize, stat.st_mtime, root_dir=MOCK_LOCAL_DIR)

        # 3. If 'fully_backed_up' or 'cloud_only', insert into Google Drive cache
        if ftype in ("fully_backed_up", "cloud_only"):
            dummy_gdrive_id = f"gdrive_mock_id_{fname.lower()}"
            upsert_gdrive_file(
                id=dummy_gdrive_id,
                name=fname,
                size=fsize,
                md5_checksum=f"mockmd5_{fname.lower()}",
                mime_type="application/octet-stream",
                parent_id="mock_gdrive_folder_id",
                web_view_link=f"https://drive.google.com/file/d/{dummy_gdrive_id}/view",
                modified_time="2026-10-25T01:00:00Z"
            )

    set_setting("cfx_path", MOCK_CFX_DIR)
    set_local_backup_paths([MOCK_LOCAL_DIR])
    set_gdrive_folder_ids(["mock_camera_backup_folder"])

    return {
        "success": True,
        "cfx_path": MOCK_CFX_DIR,
        "local_backup_path": MOCK_LOCAL_DIR,
        "files_created": len(created_card_files)
    }
