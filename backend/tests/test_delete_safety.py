import threading

import pytest
import requests
from fastapi.testclient import TestClient

import database
import gdrive
import main
import scanner
from conftest import write_media_file


def test_delete_refuses_unverified_filename_only_and_md5_mismatch(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    card_file = card_dir / "DCIM" / "100EOSR5" / "IMG_1000.JPG"
    local_file = backup_dir / "IMG_1000.JPG"
    write_media_file(card_file, b"REAL_CARD_IMAGE_A" * 100)
    # Same filename, different content (simulating filename_only false match / MD5 mismatch)
    write_media_file(local_file, b"DIFFERENT_BACKUP_B" * 100)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/IMG_1000.JPG",
            "filename": "IMG_1000.JPG",
            "file_size": card_file.stat().st_size,
            "extension": ".JPG",
            "mtime": card_file.stat().st_mtime,
            "match_mode": "filename_only",
            "local_status": "MATCHED",
            "local_path": str(local_file),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        }
    ], card_path=str(card_dir))

    res = scanner.delete_backed_up_files_from_card(str(card_dir), ["DCIM/100EOSR5/IMG_1000.JPG"])
    assert res["deleted_count"] == 0
    assert len(res["errors"]) == 1
    assert "failed live size + MD5 verification" in res["errors"][0]
    assert card_file.is_file()


def test_delete_cloud_only_requires_flag_and_live_drive_verification(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    card_file = card_dir / "DCIM" / "100EOSR5" / "CLOUD_1.JPG"
    card_md5 = write_media_file(card_file, b"CLOUD_ONLY_PHOTO" * 100)

    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/CLOUD_1.JPG",
            "filename": "CLOUD_1.JPG",
            "file_size": card_file.stat().st_size,
            "extension": ".JPG",
            "mtime": card_file.stat().st_mtime,
            "md5": card_md5,
            "local_status": "MISSING",
            "local_path": None,
            "gdrive_status": "MATCHED",
            "gdrive_id": "gd_cloud_1",
            "gdrive_md5": card_md5,
            "overall_status": "CLOUD_ONLY",
        }
    ], card_path=str(card_dir))

    # 1. Refused when allow_cloud_only=False
    res_blocked = scanner.delete_backed_up_files_from_card(
        str(card_dir), ["DCIM/100EOSR5/CLOUD_1.JPG"], allow_cloud_only=False
    )
    assert res_blocked["deleted_count"] == 0
    assert card_file.is_file()

    # 2. Refused when allow_cloud_only=True but live Drive verification fails
    monkeypatch.setattr(scanner, "verify_gdrive_file_live", lambda **kw: (False, "MD5 mismatch on Drive"))
    res_fail = scanner.delete_backed_up_files_from_card(
        str(card_dir), ["DCIM/100EOSR5/CLOUD_1.JPG"], allow_cloud_only=True
    )
    assert res_fail["deleted_count"] == 0
    assert "MD5 mismatch on Drive" in res_fail["errors"][0]
    assert card_file.is_file()

    # 3. Succeeds when allow_cloud_only=True AND live Drive verification passes
    monkeypatch.setattr(scanner, "verify_gdrive_file_live", lambda **kw: (True, None))
    res_ok = scanner.delete_backed_up_files_from_card(
        str(card_dir), ["DCIM/100EOSR5/CLOUD_1.JPG"], allow_cloud_only=True
    )
    assert res_ok["deleted_count"] == 1
    assert res_ok["errors"] == []
    assert not card_file.exists()


def test_delete_bare_filename_collision_across_subfolders(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    f100 = card_dir / "DCIM" / "100EOSR5" / "IMG_0001.JPG"
    f101 = card_dir / "DCIM" / "101EOSR5" / "IMG_0001.JPG"
    b100 = backup_dir / "100_IMG_0001.JPG"
    b101 = backup_dir / "101_IMG_0001.JPG"

    md5_100 = write_media_file(f100, b"SUBFOLDER_100_CONTENT" * 100)
    md5_101 = write_media_file(f101, b"SUBFOLDER_101_CONTENT" * 100)
    write_media_file(b100, b"SUBFOLDER_100_CONTENT" * 100)
    write_media_file(b101, b"SUBFOLDER_101_CONTENT" * 100)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/IMG_0001.JPG",
            "filename": "IMG_0001.JPG",
            "file_size": f100.stat().st_size,
            "extension": ".JPG",
            "mtime": f100.stat().st_mtime,
            "md5": md5_100,
            "local_status": "MATCHED",
            "local_path": str(b100),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/101EOSR5/IMG_0001.JPG",
            "filename": "IMG_0001.JPG",
            "file_size": f101.stat().st_size,
            "extension": ".JPG",
            "mtime": f101.stat().st_mtime,
            "md5": md5_101,
            "local_status": "MATCHED",
            "local_path": str(b101),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
    ], card_path=str(card_dir))

    # Bare filename MUST be refused
    res_bare = scanner.delete_backed_up_files_from_card(str(card_dir), ["IMG_0001.JPG"])
    assert res_bare["deleted_count"] == 0
    assert f100.is_file() and f101.is_file()

    # Exact rel_path deletes ONLY 100EOSR5/IMG_0001.JPG and leaves 101EOSR5/IMG_0001.JPG untouched
    res_exact = scanner.delete_backed_up_files_from_card(str(card_dir), ["DCIM/100EOSR5/IMG_0001.JPG"])
    assert res_exact["deleted_count"] == 1
    assert not f100.exists()
    assert f101.is_file()


def test_update_card_file_status_clears_local_path_to_sql_null(isolated_env):
    card_dir = isolated_env["card_dir"]
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/NULLTEST.JPG",
            "filename": "NULLTEST.JPG",
            "file_size": 2048,
            "extension": ".JPG",
            "mtime": 1700000000.0,
            "local_status": "MATCHED",
            "local_path": str(isolated_env["backup_dir"] / "NULLTEST.JPG"),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        }
    ], card_path=str(card_dir))

    database.update_card_file_status(
        rel_path="DCIM/100EOSR5/NULLTEST.JPG",
        card_path=str(card_dir),
        local_status="MISSING",
        local_path=None,
        overall_status="NEW",
    )

    rows = database.get_card_files_list(card_path=str(card_dir))
    assert len(rows) == 1
    assert rows[0]["local_status"] == "MISSING"
    assert rows[0]["local_path"] is None
    assert rows[0]["overall_status"] == "NEW"


def test_delete_fails_fast_on_local_size_mismatch_without_hashing(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    card_file = card_dir / "DCIM" / "100EOSR5" / "SIZE_DIFF.JPG"
    local_file = backup_dir / "SIZE_DIFF.JPG"
    write_media_file(card_file, b"CARD_CONTENT_LONGER" * 100)
    write_media_file(local_file, b"SHORT" * 10)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/SIZE_DIFF.JPG",
            "filename": "SIZE_DIFF.JPG",
            "file_size": card_file.stat().st_size,
            "extension": ".JPG",
            "mtime": card_file.stat().st_mtime,
            "local_status": "MATCHED",
            "local_path": str(local_file),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        }
    ], card_path=str(card_dir))

    hash_calls = []
    orig_compute_md5 = scanner.compute_file_md5

    def spy_compute_md5(path, *args, **kwargs):
        hash_calls.append(path)
        return orig_compute_md5(path, *args, **kwargs)

    monkeypatch.setattr(scanner, "compute_file_md5", spy_compute_md5)

    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        ["DCIM/100EOSR5/SIZE_DIFF.JPG"],
        allow_cloud_only=False,
    )
    assert res["deleted_count"] == 0
    assert len(res["errors"]) == 1
    assert "failed live size + MD5 verification" in res["errors"][0]
    assert hash_calls == []
    assert card_file.is_file()


def test_delete_cloud_only_batch_uses_shared_keepalive_verifier(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    files_spec = [
        ("gd_ok_1", "DCIM/100EOSR5/OK_1.JPG", b"VALID_CLOUD_1_" * 100),
        ("gd_ok_401", "DCIM/100EOSR5/OK_401.JPG", b"VALID_CLOUD_401_" * 100),
        ("gd_trashed", "DCIM/100EOSR5/TRASHED.JPG", b"TRASHED_CLOUD_" * 100),
        ("gd_size_bad", "DCIM/100EOSR5/BADSIZE.JPG", b"BADSIZE_CLOUD_" * 100),
        ("gd_missing", "DCIM/100EOSR5/NOTFOUND.JPG", b"MISSING_CLOUD_" * 100),
    ]

    records = []
    meta_by_id = {}
    for fid, rel, payload in files_spec:
        p = card_dir / rel
        md5 = write_media_file(p, payload)
        sz = p.stat().st_size
        records.append({
            "card_path": str(card_dir),
            "rel_path": rel,
            "filename": p.name,
            "file_size": sz,
            "extension": ".JPG",
            "mtime": p.stat().st_mtime,
            "md5": md5,
            "local_status": "MISSING",
            "local_path": None,
            "gdrive_status": "MATCHED",
            "gdrive_id": fid,
            "gdrive_md5": md5,
            "overall_status": "CLOUD_ONLY",
        })
        if fid == "gd_ok_1":
            meta_by_id[fid] = (200, {"id": fid, "name": p.name, "size": str(sz), "md5Checksum": md5, "trashed": False})
        elif fid == "gd_ok_401":
            meta_by_id[fid] = (200, {"id": fid, "name": p.name, "size": str(sz), "md5Checksum": md5, "trashed": False})
        elif fid == "gd_trashed":
            meta_by_id[fid] = (200, {"id": fid, "name": p.name, "size": str(sz), "md5Checksum": md5, "trashed": True})
        elif fid == "gd_size_bad":
            meta_by_id[fid] = (200, {"id": fid, "name": p.name, "size": str(sz + 99), "md5Checksum": md5, "trashed": False})
        elif fid == "gd_missing":
            meta_by_id[fid] = (404, {})

    database.save_card_scan_results(records, card_path=str(card_dir))

    class FakeCreds:
        def __init__(self):
            self.token = "tok_initial"
            self.refresh_token = "ref_1"
            self.expired = False
            self.valid = True
            self.refresh_calls = 0

        def refresh(self, req):
            self.refresh_calls += 1
            self.token = "tok_refreshed"
            self.expired = False
            self.valid = True

    fake_creds = FakeCreds()
    cred_calls = {"count": 0}

    def fake_get_creds():
        cred_calls["count"] += 1
        return fake_creds

    monkeypatch.setattr(gdrive, "get_drive_credentials", fake_get_creds)
    monkeypatch.setattr(gdrive, "_persist_credentials", lambda c: None)
    monkeypatch.setattr(
        gdrive,
        "build",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("build() should not be called by batch verifier")),
    )

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.headers = {}
            self.text = ""

        def json(self):
            return self._payload

    session_lock = threading.Lock()
    seen_sessions = set()
    seen_tokens = []
    first_401_done = {"gd_ok_401": False}

    def fake_session_get(self, url, params=None, headers=None, timeout=None):
        fid = url.rsplit("/", 1)[-1]
        auth = (headers or {}).get("Authorization", "")
        with session_lock:
            seen_sessions.add(id(self))
            seen_tokens.append((fid, auth))
            if fid == "gd_ok_401" and not first_401_done["gd_ok_401"] and auth == "Bearer tok_initial":
                first_401_done["gd_ok_401"] = True
                return FakeResp(401, {})
        status, body = meta_by_id[fid]
        return FakeResp(status, body)

    monkeypatch.setattr(requests.Session, "get", fake_session_get)

    hashed_files = []
    orig_compute_md5 = scanner.compute_file_md5

    def spy_compute_md5(path, *args, **kwargs):
        hashed_files.append(str(path))
        return orig_compute_md5(path, *args, **kwargs)

    monkeypatch.setattr(scanner, "compute_file_md5", spy_compute_md5)

    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        [r["rel_path"] for r in records],
        allow_cloud_only=True,
    )

    assert cred_calls["count"] == 1
    assert len(seen_sessions) == 1
    assert fake_creds.refresh_calls == 1
    assert res["deleted_count"] == 2
    assert len(res["errors"]) == 3
    assert not (card_dir / "DCIM" / "100EOSR5" / "OK_1.JPG").exists()
    assert not (card_dir / "DCIM" / "100EOSR5" / "OK_401.JPG").exists()
    assert (card_dir / "DCIM" / "100EOSR5" / "TRASHED.JPG").is_file()
    assert (card_dir / "DCIM" / "100EOSR5" / "BADSIZE.JPG").is_file()
    assert (card_dir / "DCIM" / "100EOSR5" / "NOTFOUND.JPG").is_file()
    # Trashed, size-mismatched, and 404 files must fail fast before hashing
    hashed_names = {p.replace("\\", "/").rsplit("/", 1)[-1] for p in hashed_files}
    assert hashed_names == {"OK_1.JPG", "OK_401.JPG"}


def test_delete_parallel_local_batch_and_dcim_pruning(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]

    records = []
    expected_freed = 0
    for i in range(10):
        rel = f"DCIM/100EOSR5/BATCH_{i:02d}.JPG"
        card_file = card_dir / rel
        local_file = backup_dir / f"BATCH_{i:02d}.JPG"
        payload = f"VALID_BATCH_IMAGE_{i:02d}_".encode("ascii") * 100
        md5 = write_media_file(card_file, payload)
        write_media_file(local_file, payload)
        sz = card_file.stat().st_size
        expected_freed += sz
        records.append({
            "card_path": str(card_dir),
            "rel_path": rel,
            "filename": f"BATCH_{i:02d}.JPG",
            "file_size": sz,
            "extension": ".JPG",
            "mtime": card_file.stat().st_mtime,
            "md5": md5,
            "local_status": "MATCHED",
            "local_path": str(local_file),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        })

    # 1 same-size MD5 mismatch in another subfolder that must stay untouched
    bad_rel = "DCIM/101EOSR5/BAD_MD5.JPG"
    bad_card = card_dir / bad_rel
    bad_local = backup_dir / "BAD_MD5.JPG"
    write_media_file(bad_card, b"SAME_LEN_AAA" * 100)
    write_media_file(bad_local, b"SAME_LEN_BBB" * 100)
    records.append({
        "card_path": str(card_dir),
        "rel_path": bad_rel,
        "filename": "BAD_MD5.JPG",
        "file_size": bad_card.stat().st_size,
        "extension": ".JPG",
        "mtime": bad_card.stat().st_mtime,
        "local_status": "MATCHED",
        "local_path": str(bad_local),
        "gdrive_status": "MISSING",
        "overall_status": "LOCAL_ONLY",
    })

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results(records, card_path=str(card_dir))

    progress_events = []
    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        [r["rel_path"] for r in records],
        progress_callback=progress_events.append,
    )

    assert res["deleted_count"] == 10
    assert res["freed_bytes"] == expected_freed
    assert len(res["errors"]) == 1
    assert "failed live size + MD5 verification" in res["errors"][0]

    # Empty 100EOSR5 subfolder pruned, DCIM root + 101EOSR5/BAD_MD5.JPG preserved
    assert not (card_dir / "DCIM" / "100EOSR5").exists()
    assert (card_dir / "DCIM").is_dir()
    assert bad_card.is_file()

    # Remaining cache rows contain only BAD_MD5.JPG
    remaining = database.get_card_files_list(card_path=str(card_dir))
    assert [r["filename"] for r in remaining] == ["BAD_MD5.JPG"]

    # Progress events report monotonically increasing indices and end at 100%
    assert progress_events
    indices = [e["file_index"] for e in progress_events]
    assert indices == sorted(indices)
    assert progress_events[-1]["file_index"] == len(records)
    assert progress_events[-1]["total_files"] == len(records)
    assert progress_events[-1]["percent"] == 100.0


def test_delete_local_staging_folder_cloud_only_succeeds_and_requires_opt_in(isolated_env, monkeypatch):
    staging_dir = isolated_env["backup_dir"] / "DUMP"
    staging_dir.mkdir(parents=True, exist_ok=True)
    dump_file = staging_dir / "DSCF0297.JPG"
    md5 = write_media_file(dump_file, b"LOCAL_FOLDER_CLOUD_ONLY_" * 100)

    database.set_local_backup_paths([str(isolated_env["backup_dir"])])
    database.set_staging_paths([str(staging_dir)])
    database.set_staging_path(str(staging_dir))
    database.set_active_source_mode("staging")
    database.save_card_scan_results([
        {
            "card_path": str(staging_dir),
            "rel_path": "DSCF0297.JPG",
            "filename": "DSCF0297.JPG",
            "file_size": dump_file.stat().st_size,
            "extension": ".JPG",
            "mtime": dump_file.stat().st_mtime,
            "md5": md5,
            "local_status": "MISSING",
            "local_path": None,
            "gdrive_status": "MATCHED",
            "gdrive_id": "gd_dump_1",
            "gdrive_md5": md5,
            "overall_status": "CLOUD_ONLY",
        }
    ], card_path=str(staging_dir))

    res_blocked = scanner.delete_backed_up_files_from_card(
        str(staging_dir),
        ["DSCF0297.JPG"],
        allow_cloud_only=False,
        allow_backup_overlap=True,
    )
    assert res_blocked["deleted_count"] == 0
    assert "allow_cloud_only is disabled" in res_blocked["errors"][0]
    assert dump_file.is_file()

    monkeypatch.setattr(scanner, "verify_gdrive_file_live", lambda **kw: (True, None))
    res_ok = scanner.delete_backed_up_files_from_card(
        str(staging_dir),
        ["DSCF0297.JPG"],
        allow_cloud_only=True,
        allow_backup_overlap=True,
    )
    assert res_ok["deleted_count"] == 1
    assert res_ok["errors"] == []
    assert not dump_file.exists()


def test_delete_repairs_legacy_self_referential_local_path_for_staging_only(isolated_env, monkeypatch):
    staging_dir = isolated_env["backup_dir"] / "DUMP"
    staging_dir.mkdir(parents=True, exist_ok=True)
    dump_file = staging_dir / "DSCF0297.RAF"
    md5 = write_media_file(dump_file, b"LEGACY_SELF_MATCHED_RAF_" * 100)

    database.set_local_backup_paths([str(isolated_env["backup_dir"])])
    database.set_staging_paths([str(staging_dir)])
    database.set_staging_path(str(staging_dir))
    database.set_active_source_mode("staging")
    database.save_card_scan_results([
        {
            "card_path": str(staging_dir),
            "rel_path": "DSCF0297.RAF",
            "filename": "DSCF0297.RAF",
            "file_size": dump_file.stat().st_size,
            "extension": ".RAF",
            "mtime": dump_file.stat().st_mtime,
            "md5": md5,
            "local_status": "MATCHED",
            "local_path": str(dump_file),
            "gdrive_status": "MATCHED",
            "gdrive_id": "gd_dump_raf",
            "gdrive_md5": md5,
            "overall_status": "FULLY_BACKED_UP",
        }
    ], card_path=str(staging_dir))

    # 1. External card deletion (allow_backup_overlap=False) still hard-blocks self-referential local_path
    card_dir = isolated_env["card_dir"]
    card_file = card_dir / "DCIM" / "100EOSR5" / "SELF.JPG"
    card_md5 = write_media_file(card_file, b"CARD_SELF_TEST_" * 100)
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/SELF.JPG",
            "filename": "SELF.JPG",
            "file_size": card_file.stat().st_size,
            "extension": ".JPG",
            "mtime": card_file.stat().st_mtime,
            "md5": card_md5,
            "local_status": "MATCHED",
            "local_path": str(card_file),
            "gdrive_status": "MATCHED",
            "gdrive_id": "gd_card_self",
            "gdrive_md5": card_md5,
            "overall_status": "FULLY_BACKED_UP",
        }
    ], card_path=str(card_dir))

    monkeypatch.setattr(scanner, "verify_gdrive_file_live", lambda **kw: (True, None))
    res_card_blocked = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        ["DCIM/100EOSR5/SELF.JPG"],
        allow_cloud_only=True,
        allow_backup_overlap=False,
    )
    assert res_card_blocked["deleted_count"] == 0
    assert "points inside the card itself" in res_card_blocked["errors"][0]
    assert card_file.is_file()

    # 2. Local folder with legacy self-referential local_path safely falls through to live Drive verify and deletes
    res_staging_ok = scanner.delete_backed_up_files_from_card(
        str(staging_dir),
        ["DSCF0297.RAF"],
        allow_cloud_only=True,
        allow_backup_overlap=True,
    )
    assert res_staging_ok["deleted_count"] == 1
    assert res_staging_ok["errors"] == []
    assert not dump_file.exists()

    # 3. purge_invalid_card_cache also repairs remaining self-matched rows to CLOUD_ONLY
    database.purge_invalid_card_cache()
    repaired_card_rows = database.get_card_files_list(card_path=str(card_dir))
    assert len(repaired_card_rows) == 1
    assert repaired_card_rows[0]["local_status"] == "MISSING"
    assert repaired_card_rows[0]["local_path"] is None
    assert repaired_card_rows[0]["overall_status"] == "CLOUD_ONLY"


def test_copy_from_local_folder_allows_separate_dest_and_blocks_overlap(isolated_env):
    root_tmp = isolated_env["tmp_path"]
    staging_dir = isolated_env["backup_dir"] / "DUMP"
    staging_dir.mkdir(parents=True, exist_ok=True)
    separate_dest = root_tmp / "external_nas_backup"
    separate_dest.mkdir(parents=True, exist_ok=True)

    dump_file = staging_dir / "LOCAL_01.JPG"
    write_media_file(dump_file, b"COPY_STAGING_TO_SEPARATE_" * 100)

    database.set_staging_paths([str(staging_dir)])
    database.set_staging_path(str(staging_dir))
    database.set_active_source_mode("staging")
    database.set_local_backup_paths([str(isolated_env["backup_dir"])])
    scanner.scan_card_and_match(
        str(staging_dir),
        [str(isolated_env["backup_dir"])],
        matching_mode="filename_and_size",
        allow_backup_overlap=True,
    )

    # HTTP endpoint rejects overlapping target destination (staging_dir inside backup_dir)
    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}
    r_overlap = client.post("/api/actions/copy-to-local", json={"files": ["LOCAL_01.JPG"]}, headers=headers)
    assert r_overlap.status_code == 400
    assert "overlapping backup directory" in r_overlap.json()["detail"].lower()

    # Direct call or configured separate non-overlapping destination succeeds cleanly
    res_ok = scanner.copy_files_to_local(
        str(staging_dir),
        target_local_dir=str(separate_dest),
        files_to_copy=["LOCAL_01.JPG"],
        allow_backup_overlap=True,
    )
    assert res_ok["copied_count"] == 1
    assert res_ok["errors"] == []
    assert any(separate_dest.rglob("LOCAL_01.JPG"))


def test_delete_cloud_only_aborts_fast_with_single_clean_dns_error(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    records = []
    for idx in range(12):
        rel = f"DCIM/100EOSR5/DNS_{idx:02d}.JPG"
        p = card_dir / rel
        md5 = write_media_file(p, f"DNS_TEST_{idx}_".encode() * 100)
        records.append({
            "card_path": str(card_dir),
            "rel_path": rel,
            "filename": p.name,
            "file_size": p.stat().st_size,
            "extension": ".JPG",
            "mtime": p.stat().st_mtime,
            "md5": md5,
            "local_status": "MISSING",
            "local_path": None,
            "gdrive_status": "MATCHED",
            "gdrive_id": f"gd_dns_{idx}",
            "gdrive_md5": md5,
            "overall_status": "CLOUD_ONLY",
        })
    database.save_card_scan_results(records, card_path=str(card_dir))

    class FakeCreds:
        token = "tok_dns"
        refresh_token = "ref_dns"
        expired = False
        valid = True

    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: FakeCreds())
    monkeypatch.setattr(gdrive.time, "sleep", lambda _d: None)
    monkeypatch.setattr(scanner, "DELETE_VERIFY_WORKERS", 1)

    called_ids = []

    def fail_dns_get(self, url, params=None, headers=None, timeout=None):
        called_ids.append(url.rsplit("/", 1)[-1])
        raise requests.ConnectionError(
            "HTTPSConnectionPool(host='www.googleapis.com', port=443): "
            "NameResolutionError(\"Failed to resolve 'www.googleapis.com'\")"
        )

    monkeypatch.setattr(requests.Session, "get", fail_dns_get)

    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        [r["rel_path"] for r in records],
        allow_cloud_only=True,
    )

    assert res["deleted_count"] == 0
    # Only the first file was attempted (1 initial + 2 net retries = 3 calls); remaining 11 files aborted immediately
    assert set(called_ids) == {"gd_dns_0"}
    assert len(called_ids) == 3
    assert len(res["errors"]) == 1
    assert "Cannot reach Google Drive" in res["errors"][0]
    assert "HTTPSConnectionPool" not in res["errors"][0]
    for r in records:
        assert (card_dir / r["rel_path"]).is_file()


def test_delete_cloud_only_commits_gradually_when_another_file_is_404_or_network_drops(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    spec = [
        ("gd_ok_1", "DCIM/100EOSR5/STEP_1_OK.JPG", b"STEP_1_OK_" * 100),
        ("gd_404_2", "DCIM/100EOSR5/STEP_2_404.JPG", b"STEP_2_404_" * 100),
        ("gd_drop_3", "DCIM/100EOSR5/STEP_3_DROP.JPG", b"STEP_3_DROP_" * 100),
        ("gd_skip_4", "DCIM/100EOSR5/STEP_4_SKIP.JPG", b"STEP_4_SKIP_" * 100),
    ]
    records = []
    meta_by_id = {}
    for fid, rel, payload in spec:
        p = card_dir / rel
        md5 = write_media_file(p, payload)
        sz = p.stat().st_size
        records.append({
            "card_path": str(card_dir),
            "rel_path": rel,
            "filename": p.name,
            "file_size": sz,
            "extension": ".JPG",
            "mtime": p.stat().st_mtime,
            "md5": md5,
            "local_status": "MISSING",
            "local_path": None,
            "gdrive_status": "MATCHED",
            "gdrive_id": fid,
            "gdrive_md5": md5,
            "overall_status": "CLOUD_ONLY",
        })
        if fid == "gd_ok_1":
            meta_by_id[fid] = (200, {"id": fid, "name": p.name, "size": str(sz), "md5Checksum": md5, "trashed": False})
        elif fid == "gd_404_2":
            meta_by_id[fid] = (404, {})

    database.save_card_scan_results(records, card_path=str(card_dir))

    class FakeCreds:
        token = "tok_gradual"
        refresh_token = "ref_gradual"
        expired = False
        valid = True

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.headers = {}
            self.text = ""

        def json(self):
            return self._payload

    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: FakeCreds())
    monkeypatch.setattr(gdrive.time, "sleep", lambda _d: None)
    monkeypatch.setattr(scanner, "DELETE_VERIFY_WORKERS", 1)

    mid_batch_checks = {}
    called_ids = []

    def fake_session_get(self, url, params=None, headers=None, timeout=None):
        fid = url.rsplit("/", 1)[-1]
        called_ids.append(fid)
        if fid in ("gd_drop_3", "gd_skip_4"):
            # Verify STEP_1_OK.JPG was already removed from BOTH disk and SQLite before later files ran
            remaining_rels = {r["rel_path"] for r in database.get_card_files_list(card_path=str(card_dir))}
            mid_batch_checks["ok1_on_disk"] = (card_dir / "DCIM/100EOSR5/STEP_1_OK.JPG").exists()
            mid_batch_checks["ok1_in_db"] = "DCIM/100EOSR5/STEP_1_OK.JPG" in remaining_rels
            raise requests.ConnectionError("Failed to resolve 'www.googleapis.com'")
        status, body = meta_by_id[fid]
        return FakeResp(status, body)

    monkeypatch.setattr(requests.Session, "get", fake_session_get)

    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        [r["rel_path"] for r in records],
        allow_cloud_only=True,
    )

    assert mid_batch_checks == {"ok1_on_disk": False, "ok1_in_db": False}
    assert "gd_skip_4" not in called_ids
    assert res["deleted_count"] == 1
    assert not (card_dir / "DCIM/100EOSR5/STEP_1_OK.JPG").exists()
    assert (card_dir / "DCIM/100EOSR5/STEP_2_404.JPG").is_file()
    assert (card_dir / "DCIM/100EOSR5/STEP_3_DROP.JPG").is_file()
    assert (card_dir / "DCIM/100EOSR5/STEP_4_SKIP.JPG").is_file()
    assert len(res["errors"]) == 2
    assert "was not found (404)" in res["errors"][0]
    assert "Cannot reach Google Drive" in res["errors"][1]
