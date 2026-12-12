import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import database
import folder_picker
import mock_generator
import scanner
import thumbnail_service
import volume_detector
from conftest import write_media_file


def test_realpath_overlap_blocks_backup_and_system_drive_aliases(isolated_env, monkeypatch):
    tmp_path = isolated_env["tmp_path"]
    backup_dir = isolated_env["backup_dir"]
    alias_card = tmp_path / "subst_or_junction_alias"
    alias_card.mkdir(parents=True, exist_ok=True)

    # Simulate a Windows SUBST drive / directory junction pointing alias_card -> backup_dir
    orig_realpath = database.os.path.realpath

    def fake_realpath(p):
        norm_p = os.path.normcase(os.path.normpath(os.path.abspath(str(p))))
        norm_alias = os.path.normcase(os.path.normpath(os.path.abspath(str(alias_card))))
        if norm_p == norm_alias:
            return str(backup_dir)
        if norm_p.startswith(norm_alias + os.sep):
            return str(backup_dir) + norm_p[len(norm_alias):]
        return orig_realpath(p)

    monkeypatch.setattr(database.os.path, "realpath", fake_realpath)

    assert database.paths_overlap(str(alias_card), str(backup_dir)) is True
    assert volume_detector.is_drive_local_backup(str(alias_card), local_paths=[str(backup_dir)]) is True

    with pytest.raises(ValueError, match="overlaps configured"):
        volume_detector.validate_card_path_against_backups(str(alias_card), local_paths=[str(backup_dir)])

    # local_save_path must also be guarded even if local_backup_paths wasn't passed
    save_only_dir = tmp_path / "save_only_dir"
    save_only_dir.mkdir(parents=True, exist_ok=True)
    database.set_local_backup_paths([])
    database.set_local_save_path(str(save_only_dir))
    with pytest.raises(ValueError, match="overlaps configured"):
        volume_detector.validate_card_path_against_backups(str(save_only_dir))

    # Staging bare-drive-root check must also resolve realpath (rejecting junction to C:\ or D:\)
    sys_drive = database.clean_path(os.environ.get("SystemDrive", "C:") + "\\")
    monkeypatch.setattr(
        database.os.path,
        "realpath",
        lambda p: sys_drive if os.path.normcase(os.path.abspath(str(p))) == os.path.normcase(os.path.abspath(str(alias_card))) else orig_realpath(p),
    )
    assert database.is_system_drive_root(str(alias_card)) is True
    assert volume_detector.is_system_drive(str(alias_card)) is True
    with pytest.raises(ValueError):
        volume_detector.validate_staging_path(str(alias_card))


def test_delete_blocks_inode_swap_and_ancestor_realpath_escape_and_missing_local_toctou(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])

    # 1. Inode swap despite identical size and mtime_ns
    f_ino = card_dir / "DCIM" / "100EOSR5" / "INODE_SWAP.JPG"
    b_ino = backup_dir / "INODE_SWAP.JPG"
    payload = b"INODE_TOCTOU_TEST_" * 100
    md5_ino = write_media_file(f_ino, payload)
    write_media_file(b_ino, payload)

    # 2. Ancestor realpath escape right before os.remove
    f_esc = card_dir / "DCIM" / "100EOSR5" / "ANCESTOR_ESC.JPG"
    b_esc = backup_dir / "ANCESTOR_ESC.JPG"
    md5_esc = write_media_file(f_esc, b"ANCESTOR_ESC_TEST_" * 100)
    write_media_file(b_esc, b"ANCESTOR_ESC_TEST_" * 100)

    # 3. Local backup disappears after hashing right before os.remove
    f_loc = card_dir / "DCIM" / "100EOSR5" / "LOCAL_VANISH.JPG"
    b_loc = backup_dir / "LOCAL_VANISH.JPG"
    md5_loc = write_media_file(f_loc, b"LOCAL_VANISH_TEST_" * 100)
    write_media_file(b_loc, b"LOCAL_VANISH_TEST_" * 100)

    rows = [
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/INODE_SWAP.JPG",
            "filename": "INODE_SWAP.JPG",
            "file_size": f_ino.stat().st_size,
            "extension": ".JPG",
            "mtime": f_ino.stat().st_mtime,
            "md5": md5_ino,
            "local_status": "MATCHED",
            "local_path": str(b_ino),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/ANCESTOR_ESC.JPG",
            "filename": "ANCESTOR_ESC.JPG",
            "file_size": f_esc.stat().st_size,
            "extension": ".JPG",
            "mtime": f_esc.stat().st_mtime,
            "md5": md5_esc,
            "local_status": "MATCHED",
            "local_path": str(b_esc),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/LOCAL_VANISH.JPG",
            "filename": "LOCAL_VANISH.JPG",
            "file_size": f_loc.stat().st_size,
            "extension": ".JPG",
            "mtime": f_loc.stat().st_mtime,
            "md5": md5_loc,
            "local_status": "MATCHED",
            "local_path": str(b_loc),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
    ]
    database.save_card_scan_results(rows, card_path=str(card_dir))

    orig_lstat = os.lstat
    lstat_counts = {}

    def spy_lstat(path, *a, **kw):
        st = orig_lstat(path, *a, **kw)
        norm = os.path.normcase(os.path.abspath(str(path)))
        lstat_counts[norm] = lstat_counts.get(norm, 0) + 1
        # Call 1 = _is_reparse_or_symlink, Call 2 = initial card_stat, Call 3+ = pre-unlink check
        if norm == os.path.normcase(str(f_ino)) and lstat_counts[norm] >= 3:
            # Return identical size & mtime_ns but different inode
            return SimpleNamespace(
                st_mode=st.st_mode,
                st_size=st.st_size,
                st_mtime_ns=st.st_mtime_ns,
                st_dev=st.st_dev or 1,
                st_ino=(st.st_ino or 1) + 999999,
                st_file_attributes=getattr(st, "st_file_attributes", 0),
            )
        return st

    orig_resolve_real = scanner.resolve_real_path
    esc_real_calls = {"n": 0}

    def spy_resolve_real(p):
        norm = os.path.normcase(os.path.abspath(str(p)))
        if norm == os.path.normcase(str(f_esc)):
            esc_real_calls["n"] += 1
            if esc_real_calls["n"] >= 2:
                return str(isolated_env["tmp_path"] / "outside_junction_target" / "ANCESTOR_ESC.JPG")
        return orig_resolve_real(p)

    orig_compute_md5 = scanner.compute_file_md5

    def spy_md5(path, *a, **kw):
        res = orig_compute_md5(path, *a, **kw)
        if os.path.normcase(os.path.abspath(str(path))) == os.path.normcase(str(b_loc)):
            # Delete local backup immediately after its MD5 was computed
            b_loc.unlink()
        return res

    monkeypatch.setattr(scanner.os, "lstat", spy_lstat)
    monkeypatch.setattr(scanner, "resolve_real_path", spy_resolve_real)
    monkeypatch.setattr(scanner, "compute_file_md5", spy_md5)
    monkeypatch.setattr(scanner, "DELETE_VERIFY_WORKERS", 1)

    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        [r["rel_path"] for r in rows],
    )
    assert res["deleted_count"] == 0
    assert len(res["errors"]) == 3
    assert any("inode changed" in e for e in res["errors"])
    assert any("escaped card root" in e for e in res["errors"])
    assert any("local backup disappeared" in e for e in res["errors"])
    assert f_ino.is_file()
    assert f_esc.is_file()
    assert f_loc.is_file()


def test_delete_unexpected_worker_exception_does_not_abort_batch(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])

    f_bad = card_dir / "DCIM" / "100EOSR5" / "A_BOOM.JPG"
    f_ok = card_dir / "DCIM" / "100EOSR5" / "B_OK.JPG"
    b_bad = backup_dir / "A_BOOM.JPG"
    b_ok = backup_dir / "B_OK.JPG"
    md5_bad = write_media_file(f_bad, b"BOOM_ITEM_" * 100)
    md5_ok = write_media_file(f_ok, b"OK_ITEM_" * 100)
    write_media_file(b_bad, b"BOOM_ITEM_" * 100)
    write_media_file(b_ok, b"OK_ITEM_" * 100)

    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/A_BOOM.JPG",
            "filename": "A_BOOM.JPG",
            "file_size": f_bad.stat().st_size,
            "extension": ".JPG",
            "mtime": f_bad.stat().st_mtime,
            "md5": md5_bad,
            "local_status": "MATCHED",
            "local_path": str(b_bad),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/B_OK.JPG",
            "filename": "B_OK.JPG",
            "file_size": f_ok.stat().st_size,
            "extension": ".JPG",
            "mtime": f_ok.stat().st_mtime,
            "md5": md5_ok,
            "local_status": "MATCHED",
            "local_path": str(b_ok),
            "gdrive_status": "MISSING",
            "overall_status": "LOCAL_ONLY",
        },
    ], card_path=str(card_dir))

    orig_delete_rows = scanner.delete_card_files

    def flaky_delete_rows(cp, rel_paths=None, row_ids=None):
        if rel_paths and "A_BOOM.JPG" in rel_paths[0]:
            raise RuntimeError("Simulated DB lock on first item")
        return orig_delete_rows(cp, rel_paths=rel_paths, row_ids=row_ids)

    monkeypatch.setattr(scanner, "delete_card_files", flaky_delete_rows)
    monkeypatch.setattr(scanner, "DELETE_VERIFY_WORKERS", 1)

    res = scanner.delete_backed_up_files_from_card(
        str(card_dir),
        ["DCIM/100EOSR5/A_BOOM.JPG", "DCIM/100EOSR5/B_OK.JPG"],
    )
    assert res["deleted_count"] == 1
    assert not f_ok.exists()
    assert any("Unexpected error processing A_BOOM.JPG" in e for e in res["errors"])


def test_removed_backup_root_entries_ignored_and_pruned(isolated_env):
    tmp_path = isolated_env["tmp_path"]
    old_backup = tmp_path / "old_backup"
    new_backup = isolated_env["backup_dir"]
    card_dir = isolated_env["card_dir"]

    img_card = card_dir / "DCIM" / "100EOSR5" / "PHOTO_1.JPG"
    img_old = old_backup / "PHOTO_1.JPG"
    img_new = new_backup / "PHOTO_2.JPG"
    payload_1 = b"REMOVED_ROOT_PHOTO_" * 100
    payload_2 = b"ACTIVE_ROOT_PHOTO_" * 100
    md5_1 = write_media_file(img_card, payload_1)
    write_media_file(img_old, payload_1)
    md5_2 = write_media_file(img_new, payload_2)

    # Index old_backup while configured, then switch configuration to new_backup only
    database.set_local_backup_paths([str(old_backup)])
    scanner.scan_all_local_backup_directories([str(old_backup)], compute_hashes=True)
    assert database.find_local_match("PHOTO_1.JPG", img_card.stat().st_size, md5_1, matching_mode="md5") is not None

    database.set_local_backup_paths([str(new_backup)])
    # Must NOT match stale entry in removed old_backup
    assert database.find_local_match("PHOTO_1.JPG", img_card.stat().st_size, md5_1, matching_mode="md5") is None

    results = scanner.scan_card_and_match(str(card_dir), [str(new_backup)], matching_mode="md5")
    assert len(results) == 1
    assert results[0]["local_status"] == "MISSING"
    assert results[0]["overall_status"] == "NEW"

    # Scanning active backup dir prunes removed old_backup rows from local_files_cache
    scanner.scan_all_local_backup_directories([str(new_backup)], compute_hashes=True)
    assert database.get_local_cache_count() == 1
    assert database.find_local_match("PHOTO_2.JPG", img_new.stat().st_size, md5_2, matching_mode="md5") is not None


def test_local_scan_skips_symlinks_pointing_outside_backup_root(isolated_env, monkeypatch):
    tmp_path = isolated_env["tmp_path"]
    backup_dir = isolated_env["backup_dir"]
    outside_dir = tmp_path / "outside_dir"
    outside_file = outside_dir / "ESCAPED.JPG"
    write_media_file(outside_file, b"OUTSIDE_SYMLINK_TARGET_" * 100)

    inside_file = backup_dir / "VALID.JPG"
    write_media_file(inside_file, b"VALID_BACKUP_FILE_" * 100)

    linked_file = backup_dir / "LINK_OUTSIDE.JPG"
    try:
        os.symlink(outside_file, linked_file)
    except OSError:
        # On Windows without Developer Mode, simulate _is_reparse_or_symlink + resolve_real_path
        write_media_file(linked_file, b"OUTSIDE_SYMLINK_TARGET_" * 100)
        orig_reparse = scanner._is_reparse_or_symlink
        monkeypatch.setattr(
            scanner,
            "_is_reparse_or_symlink",
            lambda p, st=None: True if os.path.normcase(os.path.abspath(str(p))) == os.path.normcase(str(linked_file)) else orig_reparse(p, st),
        )

    database.set_local_backup_paths([str(backup_dir)])
    count = scanner.scan_all_local_backup_directories([str(backup_dir)], compute_hashes=False)
    assert count == 1
    assert database.find_local_match("LINK_OUTSIDE.JPG", outside_file.stat().st_size, matching_mode="filename_only") is None
    assert database.find_local_match("VALID.JPG", inside_file.stat().st_size, matching_mode="filename_only") is not None


def test_copy_atomic_reservation_avoids_concurrent_overwrite_and_symlink_dst(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    src_file = card_dir / "DCIM" / "100EOSR5" / "RACE_COPY.JPG"
    payload = b"CONCURRENT_COPY_DATA_" * 100
    write_media_file(src_file, payload)

    database.set_local_backup_paths([str(backup_dir)])
    database.save_card_scan_results([
        {
            "card_path": str(card_dir),
            "rel_path": "DCIM/100EOSR5/RACE_COPY.JPG",
            "filename": "RACE_COPY.JPG",
            "file_size": src_file.stat().st_size,
            "extension": ".JPG",
            "mtime": src_file.stat().st_mtime,
            "local_status": "MISSING",
            "gdrive_status": "MISSING",
            "overall_status": "NEW",
        }
    ], card_path=str(card_dir))

    target_dst = backup_dir / "DCIM" / "100EOSR5" / "RACE_COPY.JPG"
    orig_lexists = scanner.os.path.lexists
    injected = {"done": False}

    def race_lexists(p):
        res = orig_lexists(p)
        # Simulate another process creating target_dst right after lexists() returns False
        if not injected["done"] and os.path.normcase(os.path.abspath(str(p))) == os.path.normcase(str(target_dst)):
            injected["done"] = True
            target_dst.parent.mkdir(parents=True, exist_ok=True)
            target_dst.write_bytes(b"CONCURRENT_EXTERNAL_FILE" * 10)
            return False
        return res

    monkeypatch.setattr(scanner.os.path, "lexists", race_lexists)

    res = scanner.copy_files_to_local(str(card_dir), str(backup_dir))
    assert res["copied_count"] == 1
    assert res["collisions_count"] == 1
    assert target_dst.read_bytes() == b"CONCURRENT_EXTERNAL_FILE" * 10
    sibling = backup_dir / "DCIM" / "100EOSR5" / "RACE_COPY_1.JPG"
    assert sibling.is_file()
    assert sibling.read_bytes() == payload


def test_settings_sync_thread_safe_and_case_insensitive_mock_filter(isolated_env):
    settings_path = isolated_env["settings_path"]

    def worker(idx: int):
        database.set_setting(f"concurrent_k_{idx}", f"val_{idx}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    persisted = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    for i in range(12):
        assert persisted.get(f"concurrent_k_{i}") == f"val_{i}"

    # Differently cased MOCK_DATA path must never be written to settings.json
    database.set_setting("local_backup_path", r"C:\Temp\MOCK_DATA\backup")
    persisted_after = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    assert "MOCK_DATA" not in str(persisted_after.get("local_backup_path", ""))


def test_folder_picker_cancel_does_not_launch_tkinter_fallback(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    calls = []

    def fake_run(cmd, *args, **kwargs):
        calls.append(cmd[0])
        if cmd[0] == "powershell":
            return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")
        raise AssertionError("Tkinter fallback must not run when PowerShell dialog is cancelled cleanly")

    monkeypatch.setattr(folder_picker.subprocess, "run", fake_run)
    assert folder_picker.pick_folder_native() == ""
    assert calls == ["powershell"]


def test_volume_root_mountpoint_thumbnail_exif_and_mock_idempotency(isolated_env, monkeypatch):
    # 1. NTFS folder mountpoint is preserved rather than collapsed to C:\
    if sys.platform == "win32":
        assert volume_detector._drive_root(r"C:\mnt\cfx_card") == "C:\\mnt\\cfx_card\\"
        assert volume_detector._query_windows_storage_device(r"C:\mnt\cfx_card") is None

    # 2. Bad negative EXIF offset 513 falls back cleanly instead of aborting generate_thumbnail
    raw_file = isolated_env["card_dir"] / "DCIM" / "100EOSR5" / "BAD_EXIF.CR3"
    write_media_file(raw_file, b"NOT_A_REAL_CR3_HEADER_" * 100)

    class _FakeExif:
        def get_ifd(self, _ifd_id):
            return {513: -50, 514: 8192}

        def get(self, _tag):
            return None

    class _FakeImg:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def getexif(self):
            return _FakeExif()

    monkeypatch.setattr(thumbnail_service, "THUMBS_DIR", str(isolated_env["tmp_path"] / "thumbs"))
    monkeypatch.setattr(thumbnail_service, "HAS_RAWPY", False)
    monkeypatch.setattr(thumbnail_service.Image, "open", lambda *a, **k: _FakeImg())

    thumb = thumbnail_service.generate_thumbnail(str(raw_file))
    assert thumb is not None
    assert os.path.basename(thumb).startswith("ph_")

    # 3. mock_generator repeated runs remain idempotent in gdrive_files_cache
    mock_cfx = isolated_env["tmp_path"] / "mock_data" / "cfx_card"
    mock_local = isolated_env["tmp_path"] / "mock_data" / "local_backup"
    monkeypatch.setattr(mock_generator, "MOCK_CFX_DIR", str(mock_cfx))
    monkeypatch.setattr(mock_generator, "MOCK_LOCAL_DIR", str(mock_local))

    mock_generator.generate_mock_environment()
    count_first = database.get_gdrive_cache_count()
    mock_generator.generate_mock_environment()
    count_second = database.get_gdrive_cache_count()
    assert count_first == count_second
    assert count_first > 0
