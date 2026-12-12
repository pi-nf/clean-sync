"""Comprehensive pytest suite for scripts/dedupe_d_drive.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dedupe_d_drive as dd


def write_bytes(path: Path, data: bytes, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def make_protected(root: Path) -> list[str]:
    return [str(root / "Grad Video"), str(root / "graduationFootage")]


def test_partial_and_full_hash_no_false_positives(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"

    # 1. Small same-size files differing at start/middle/end -> rejected at Stage 2
    write_bytes(root / "DCIM" / "small_a.bin", b"A" + b"X" * 100)
    write_bytes(root / "dump" / "small_b.bin", b"B" + b"X" * 100)

    # 2. Crafted 300 KB files with IDENTICAL first 64 KB, middle 64 KB, and last 64 KB,
    #    differing by ONE byte at offset 80 KB (outside partial-hash windows).
    chunk_64k = 65_536
    base = bytearray(b"M" * 300_000)
    # Put distinct markers in first, middle, last 64KB that match in both files
    base[0:10] = b"HEAD_MATCH"
    mid = (300_000 // 2) - (chunk_64k // 2)
    base[mid : mid + 9] = b"MID_MATCH"
    base[-10:] = b"TAIL_MATCH"

    file_a = bytes(base)
    alt = bytearray(base)
    alt[80_000] = ord("Z")  # Differs at 80 KB (between first 64 KB and mid window)
    file_b = bytes(alt)

    p_a = write_bytes(root / "DCIM" / "crafted_a.raw", file_a)
    p_b = write_bytes(root / "dump" / "crafted_b.raw", file_b)

    # Confirm Stage 2 partial hash actually collides on these crafted files
    assert dd.compute_partial_sha256(str(p_a), len(file_a)) == dd.compute_partial_sha256(str(p_b), len(file_b))

    # Add one genuine duplicate pair to verify detection still works
    genuine = b"GENUINE_VIDEO_CONTENT" * 5000
    write_bytes(root / "DCIM" / "real.mp4", genuine)
    write_bytes(root / "dump" / "real.mp4", genuine)

    report, _ = dd.run_scan(str(root), make_protected(root), reports, use_cache=False, quiet=True)

    assert report["stats"]["stage1_files"] == 6
    assert report["stats"]["stage2_files"] == 4  # crafted pair + real pair passed partial hash
    assert report["stats"]["verified_duplicate_sets"] == 1  # full SHA-256 separated crafted pair
    found_paths = {Path(f["path"]).name for f in report["overlap_groups"][0]["sets"][0]["files"]}
    assert found_paths == {"real.mp4"}


def test_protected_keep_only_and_tampered_plan_abort(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload_shared = b"PROJECT_CLIP_1" * 100
    gv_file = write_bytes(root / "Grad Video" / "clip1.mov", payload_shared)
    dump_file = write_bytes(root / "dump" / "clip1.mov", payload_shared)

    # Duplicate solely inside protected folders must NEVER be actionable
    payload_internal = b"INTERNAL_PROJECT_CLIP" * 100
    write_bytes(root / "Grad Video" / "take1.mov", payload_internal)
    write_bytes(root / "graduationFootage" / "take1.mov", payload_internal)

    report, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert report["stats"]["protected_only_sets"] == 1
    assert len(report["overlap_groups"]) == 1

    plan_path = scan_json.with_name("action_plan.json")
    plan = dd.run_choose(scan_json, plan_path, auto_default=True)
    assert len(plan["actions"]) == 1
    assert dd.norm_path(plan["actions"][0]["keeper_path"]) == dd.norm_path(str(gv_file))
    assert dd.norm_path(plan["actions"][0]["duplicate_path"]) == dd.norm_path(str(dump_file))

    # Tamper with action_plan.json so duplicate_path points inside Grad Video
    tampered = json.loads(plan_path.read_text(encoding="utf-8"))
    tampered["actions"][0]["duplicate_path"] = str(gv_file)
    tampered["actions"][0]["keeper_path"] = str(dump_file)
    plan_path.write_text(json.dumps(tampered), encoding="utf-8")

    with pytest.raises(dd.SafetyError):
        dd.run_quarantine(plan_path, execute=True, quiet=True)

    # Zero files moved
    assert gv_file.exists()
    assert dump_file.exists()


def test_folder_overlap_grouping_and_interactive_choices(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    # 5 distinct duplicate files between DCIM/937_FUJI and dump/fuji -> MUST collapse into 1 overlap group
    for idx in range(5):
        data = f"FUJI_FRAME_{idx}_".encode() * 100
        write_bytes(root / "DCIM" / "937_FUJI" / f"DSCF000{idx}.RAF", data)
        write_bytes(root / "dump" / "fuji" / f"DSCF000{idx}.RAF", data)

    # 3-way overlap including protected Grad Video
    tri_data = b"THREE_WAY_CLIP" * 200
    write_bytes(root / "Grad Video" / "hero.mp4", tri_data)
    write_bytes(root / "DCIM" / "100MEDIA" / "hero.mp4", tri_data)
    write_bytes(root / "dump" / "misc" / "hero.mp4", tri_data)

    report, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert len(report["overlap_groups"]) == 2

    # Group 1 is the 5-file overlap (DCIM/937_FUJI vs dump/fuji)
    grp1 = report["overlap_groups"][0]
    assert grp1["duplicate_set_count"] == 5

    # Override Group 1 to keep folder [2] (dump/fuji), and quit before Group 2 ('q')
    plan_path = scan_json.with_name("action_plan.json")
    answers_part1 = iter(["2", "q"])
    plan_partial = dd.run_choose(scan_json, plan_path, input_fn=lambda _: next(answers_part1))
    assert plan_partial["completed"] is False
    assert len(plan_partial["actions"]) == 5
    assert all("937_fuji" in a["duplicate_path"].lower() for a in plan_partial["actions"])
    assert all("dump" in a["keeper_path"].lower() for a in plan_partial["actions"])

    # Resume and test 3-way group: pick '2' (DCIM/100MEDIA) -> Grad Video MUST STILL BE KEPT!
    answers_part2 = iter(["2"])
    plan_resumed = dd.run_choose(scan_json, plan_path, resume=True, input_fn=lambda _: next(answers_part2))
    assert plan_resumed["completed"] is True
    assert len(plan_resumed["actions"]) == 6
    hero_actions = [a for a in plan_resumed["actions"] if a["duplicate_path"].endswith("hero.mp4")]
    assert len(hero_actions) == 1
    assert "dump" in hero_actions[0]["duplicate_path"].lower()

    # Verify '1,2' keeps both folders and 's' skips
    answers_keep_both = iter(["1,2", "s"])
    plan_keep_both = dd.run_choose(scan_json, scan_json.with_name("plan_both.json"), input_fn=lambda _: next(answers_keep_both))
    assert len(plan_keep_both["actions"]) == 0


def test_same_folder_duplicates_rules(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    data = b"SAME_FOLDER_JPG" * 100
    f_clean = write_bytes(root / "dump" / "IMG_001.JPG", data, mtime=1_700_000_200)
    f_copy1 = write_bytes(root / "dump" / "IMG_001 (1).JPG", data, mtime=1_700_000_100)  # oldest
    f_copy2 = write_bytes(root / "dump" / "IMG_001 - Copy.JPG", data, mtime=1_700_000_300)  # newest

    report, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert len(report["same_folder_groups"]) == 1

    # Default cleanest keeps IMG_001.JPG
    plan_clean = dd.run_choose(scan_json, scan_json.with_name("p_clean.json"), auto_default=True)
    assert len(plan_clean["actions"]) == 2
    assert {a["keeper_path"] for a in plan_clean["actions"]} == {str(f_clean)}

    # Choice '2' keeps oldest (IMG_001 (1).JPG)
    ans_old = iter(["2"])
    plan_old = dd.run_choose(scan_json, scan_json.with_name("p_old.json"), input_fn=lambda _: next(ans_old))
    assert {a["keeper_path"] for a in plan_old["actions"]} == {str(f_copy1)}

    # Choice '3' keeps newest (IMG_001 - Copy.JPG)
    ans_new = iter(["3"])
    plan_new = dd.run_choose(scan_json, scan_json.with_name("p_new.json"), input_fn=lambda _: next(ans_new))
    assert {a["keeper_path"] for a in plan_new["actions"]} == {str(f_copy2)}


def test_filesystem_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    # 0-byte files ignored
    write_bytes(root / "DCIM" / "empty1.txt", b"")
    write_bytes(root / "dump" / "empty2.txt", b"")

    # Excluded directories ignored
    write_bytes(root / "$RECYCLE.BIN" / "a.raf", b"RECYCLE" * 50)
    write_bytes(root / "dump" / "a.raf", b"RECYCLE" * 50)
    write_bytes(root / "_DUPLICATES_QUARANTINE" / "b.raf", b"QUAR" * 50)
    write_bytes(root / "dump" / "b.raf", b"QUAR" * 50)
    write_bytes(root / "DumpStack.log.tmp", b"SYS" * 50)
    write_bytes(root / "dump" / "DumpStack.log.tmp", b"SYS" * 50)

    # Hard links ignored (collapsed to 1 file)
    hl_src = write_bytes(root / "DCIM" / "hardlink.raf", b"HARDLINK_DATA" * 100)
    hl_dst = root / "dump" / "hardlink.raf"
    hl_dst.parent.mkdir(parents=True, exist_ok=True)
    os.link(hl_src, hl_dst)

    # Simulated Windows system/reparse attribute filtering
    sys_file = write_bytes(root / "DCIM" / "sys_hidden.dat", b"SYSDATA" * 50)
    write_bytes(root / "dump" / "sys_hidden.dat", b"SYSDATA" * 50)

    orig_attrs = dd.get_win_file_attributes

    def fake_attrs(p: str) -> int:
        if dd.norm_path(p) == dd.norm_path(str(sys_file)):
            return dd.FILE_ATTRIBUTE_SYSTEM
        return orig_attrs(p)

    monkeypatch.setattr(dd, "get_win_file_attributes", fake_attrs)

    report, _ = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert report["stats"]["verified_duplicate_sets"] == 0
    assert report["stats"]["skipped_zero_byte"] == 2
    assert report["stats"]["skipped_hardlinks"] == 1
    assert report["stats"]["skipped_excluded_dirs"] == 2
    assert report["stats"]["skipped_excluded_files"] >= 1
    assert report["stats"]["skipped_system_attrs"] == 1


def test_live_reverification_blocks_stale_moves(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    # Set 1: duplicate modified after scan
    k1 = write_bytes(root / "DCIM" / "k1.jpg", b"IMG_ONE_" * 100)
    d1 = write_bytes(root / "dump" / "k1.jpg", b"IMG_ONE_" * 100)

    # Set 2: keeper deleted after scan
    k2 = write_bytes(root / "DCIM" / "k2.jpg", b"IMG_TWO_" * 100)
    d2 = write_bytes(root / "dump" / "k2.jpg", b"IMG_TWO_" * 100)

    # Set 3: valid duplicate -> should move cleanly even with --byte-compare
    k3 = write_bytes(root / "DCIM" / "k3.jpg", b"IMG_THREE_" * 100)
    d3 = write_bytes(root / "dump" / "k3.jpg", b"IMG_THREE_" * 100)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("action_plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)

    # Mutate d1 and delete k2 after scan
    d1.write_bytes(b"MODIFIED" * 100)
    k2.unlink()

    res = dd.run_quarantine(plan_path, execute=True, byte_compare=True, quiet=True)
    assert res["moved_count"] == 1
    assert res["skipped_live_mismatch"] == 2
    assert k1.exists() and d1.exists()
    assert d2.exists()
    assert k3.exists() and not d3.exists()


def test_quarantine_and_restore_roundtrip(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload_a = b"CLIP_ALPHA_" * 300
    payload_b = b"CLIP_BETA_" * 300
    k_a = write_bytes(root / "DCIM" / "a.mp4", payload_a)
    d_a = write_bytes(root / "dump" / "sub" / "a.mp4", payload_a)
    k_b = write_bytes(root / "Grad Video" / "b.mov", payload_b)
    d_b = write_bytes(root / "DSCF_ROOT.mov", payload_b)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("action_plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)

    # Dry run does not move anything
    dry = dd.run_quarantine(plan_path, execute=False, quiet=True)
    assert dry["executed"] is False
    assert d_a.exists() and d_b.exists()

    # Execute quarantine
    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    assert q_res["moved_count"] == 2
    assert k_a.exists() and k_b.exists()
    assert not d_a.exists() and not d_b.exists()

    q_dir = Path(q_res["quarantine_dir"])
    assert (q_dir / "dump" / "sub" / "a.mp4").read_bytes() == payload_a
    assert (q_dir / "DSCF_ROOT.mov").read_bytes() == payload_b

    # Restore dry-run
    manifest = Path(q_res["manifest_jsonl"])
    r_dry = dd.run_restore(manifest, execute=False, quiet=True)
    assert r_dry["candidate_count"] == 2
    assert not d_a.exists()

    # Restore execute
    r_res = dd.run_restore(manifest, execute=True, quiet=True)
    assert r_res["restored_count"] == 2
    assert r_res["skipped"] == 0
    assert d_a.read_bytes() == payload_a
    assert d_b.read_bytes() == payload_b
    assert not q_dir.exists()


def test_purge_safety_and_reclaim(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    p1 = b"PURGE_ONE_" * 150
    p2 = b"PURGE_TWO_" * 150
    k1 = write_bytes(root / "DCIM" / "p1.raf", p1)
    write_bytes(root / "dump" / "p1.raf", p1)
    k2 = write_bytes(root / "DCIM" / "p2.raf", p2)
    write_bytes(root / "dump" / "p2.raf", p2)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("action_plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)
    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    manifest = Path(q_res["manifest_jsonl"])
    run_id = q_res["run_id"]
    q_dir = Path(q_res["quarantine_dir"])

    # Wrong confirm-delete token must abort
    with pytest.raises(dd.SafetyError):
        dd.run_purge(manifest, confirm_delete="wrong_id", quiet=True)
    assert (q_dir / "dump" / "p1.raf").exists()

    # Delete keeper k1 before purge -> purge MUST REFUSE to delete quarantined p1.raf!
    k1.unlink()
    purge_res = dd.run_purge(manifest, confirm_delete=run_id, verify_keepers_hash=True, quiet=True)
    assert purge_res["deleted_count"] == 1
    assert purge_res["refused_count"] == 1
    assert (q_dir / "dump" / "p1.raf").exists()  # saved because keeper was missing!
    assert not (q_dir / "dump" / "p2.raf").exists()  # deleted because k2 verified alive
    assert k2.exists()


def test_app_and_camera_metadata_exclusions(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    # Lightroom catalog package directories (.lrdata, .lrcat-data) must be skipped
    db_bytes = b"SQLITE_EMPTY_4K" * 200
    write_bytes(root / "Server_Salvaged" / "cat Helper.lrdata" / "helper.db", db_bytes)
    write_bytes(root / "Server_Salvaged" / "cat Previews.lrdata" / "helper.db", db_bytes)
    write_bytes(root / "Server_Salvaged" / "cat.lrcat-data" / "helper.db", db_bytes)

    # Sony AVF_INFO metadata dir must be skipped
    avf_bytes = b"SONY_AVF_INDEX" * 200
    write_bytes(root / "SD_Card_Recovery" / "AVF_INFO" / "AVIN0001.BNP", avf_bytes)
    write_bytes(root / "SD_Card_Recovery" / "AVF_INFO" / "AVIN0001.INP", avf_bytes)

    # Shell metadata files (desktop.ini, Thumbs.db) must be skipped
    ini_bytes = b"[.ShellClassInfo]\r\nIconResource=PackageIcon.ico,0\r\n"
    write_bytes(root / "DCIM" / "desktop.ini", ini_bytes)
    write_bytes(root / "dump" / "desktop.ini", ini_bytes)
    write_bytes(root / "DCIM" / "Thumbs.db", b"THUMBS" * 50)
    write_bytes(root / "dump" / "Thumbs.db", b"THUMBS" * 50)

    report, _ = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert report["stats"]["verified_duplicate_sets"] == 0
    assert report["stats"]["skipped_excluded_dirs"] == 4
    assert report["stats"]["skipped_excluded_files"] == 4


def test_resolve_protected_roots_additive_and_relative(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    # Adding --protect keeps defaults AND resolves relative paths under root
    res = dd.resolve_protected_roots(str(root), ["ExtraKeep", str(root / "Another")])
    norms = {dd.norm_path(p) for p in res}
    assert dd.norm_path(str(root / "Grad Video")) in norms
    assert dd.norm_path(str(root / "graduationFootage")) in norms
    assert dd.norm_path(str(root / "ExtraKeep")) in norms
    assert dd.norm_path(str(root / "Another")) in norms

    # Opting out of defaults leaves only explicitly specified folders
    res_no_def = dd.resolve_protected_roots(str(root), ["OnlyThis"], no_default_protect=True)
    assert [dd.norm_path(p) for p in res_no_def] == [dd.norm_path(str(root / "OnlyThis"))]


def test_hardlink_dedup_preserves_protected_path(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload = b"SHARED_PROTECTED_HARDLINK" * 200
    # 'dump' sorts alphabetically before 'Grad Video'
    dump_hl = write_bytes(root / "dump" / "clip.mp4", payload)
    gv_hl = root / "Grad Video" / "clip.mp4"
    gv_hl.parent.mkdir(parents=True, exist_ok=True)
    os.link(dump_hl, gv_hl)

    # 3rd independent copy in another folder
    other_copy = write_bytes(root / "other" / "clip.mp4", payload)

    report, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert report["stats"]["skipped_hardlinks"] == 1
    assert len(report["overlap_groups"]) == 1
    grp = report["overlap_groups"][0]
    folder_paths = {dd.norm_path(f["dir_path"]) for f in grp["folders"]}
    assert dd.norm_path(str(root / "Grad Video")) in folder_paths
    assert dd.norm_path(str(root / "other")) in folder_paths

    plan = dd.run_choose(scan_json, scan_json.with_name("plan.json"), auto_default=True)
    assert len(plan["actions"]) == 1
    assert dd.norm_path(plan["actions"][0]["keeper_path"]) == dd.norm_path(str(gv_hl))
    assert dd.norm_path(plan["actions"][0]["duplicate_path"]) == dd.norm_path(str(other_copy))


def test_choose_resume_rejects_mismatched_scan(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    write_bytes(root / "DCIM" / "a.jpg", b"AAA" * 100)
    write_bytes(root / "dump" / "a.jpg", b"AAA" * 100)

    _, scan1 = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = tmp_path / "shared_plan.json"
    dd.run_choose(scan1, plan_path, auto_default=True)

    _, scan2 = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    with pytest.raises(dd.SafetyError):
        dd.run_choose(scan2, plan_path, resume=True, auto_default=True)


def test_quarantine_and_purge_block_path_traversal_and_wiped_protection(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    outside = tmp_path / "Outside"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload = b"SENSITIVE_CLIP" * 200
    gv_file = write_bytes(root / "Grad Video" / "clip.mov", payload)
    dump_file = write_bytes(root / "dump" / "clip.mov", payload)
    outside_file = write_bytes(outside / "important.mov", payload)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("action_plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)

    # 1. Tamper plan so duplicate_path escapes scan root
    tampered_escape = json.loads(plan_path.read_text(encoding="utf-8"))
    tampered_escape["actions"][0]["duplicate_path"] = str(outside_file)
    escape_plan = scan_json.with_name("plan_escape.json")
    escape_plan.write_text(json.dumps(tampered_escape), encoding="utf-8")
    with pytest.raises(dd.SafetyError):
        dd.run_quarantine(escape_plan, execute=True, quiet=True)
    assert outside_file.exists()

    # 2. Tamper plan to wipe protected_roots and target Grad Video -> default protection still blocks
    tampered_prot = json.loads(plan_path.read_text(encoding="utf-8"))
    tampered_prot["protected_roots"] = []
    tampered_prot["actions"][0]["duplicate_path"] = str(gv_file)
    tampered_prot["actions"][0]["keeper_path"] = str(dump_file)
    wipe_plan = scan_json.with_name("plan_wipe_prot.json")
    wipe_plan.write_text(json.dumps(tampered_prot), encoding="utf-8")
    with pytest.raises(dd.SafetyError):
        dd.run_quarantine(wipe_plan, execute=True, quiet=True)
    assert gv_file.exists()

    # 3. Quarantine legitimately, then tamper manifest with '..' path traversal pointing at Grad Video
    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    manifest = Path(q_res["manifest_jsonl"])
    run_id = q_res["run_id"]
    rec = dd.load_manifest_records(manifest)[0]
    traversal_path = os.path.join(str(root / dd.QUARANTINE_DIR_NAME), "..", "Grad Video", "clip.mov")
    rec["quarantine_path"] = traversal_path
    rec.pop("quarantine_root", None)
    rec.pop("quarantine_run_dir", None)
    tampered_manifest = manifest.with_name("tampered_manifest.jsonl")
    tampered_manifest.write_text(json.dumps(rec) + "\n", encoding="utf-8")

    with pytest.raises(dd.SafetyError):
        dd.run_purge(tampered_manifest, confirm_delete=run_id, quiet=True)
    assert gv_file.exists()


def test_readonly_file_quarantine_and_purge_and_custom_quarantine_root(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload = b"CAMERA_LOCKED_RAW_" * 200
    keeper = write_bytes(root / "DCIM" / "DSCF1000.RAF", payload)
    ro_dup = write_bytes(root / "dump" / "DSCF1000.RAF", payload)
    os.chmod(ro_dup, stat.S_IREAD)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("action_plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)

    # Custom quarantine root inside protected folder must be rejected
    with pytest.raises(dd.SafetyError):
        dd.run_quarantine(plan_path, quarantine_root=str(root / "Grad Video" / "q"), execute=True, quiet=True)

    # Custom quarantine root outside protected folders works end-to-end with dry-run, restore, and purge
    custom_q = root / "CustomQuarantine"
    q_res = dd.run_quarantine(plan_path, quarantine_root=str(custom_q), execute=True, quiet=True)
    assert q_res["moved_count"] == 1
    manifest = Path(q_res["manifest_jsonl"])
    run_id = q_res["run_id"]
    assert custom_q.exists()

    # Purge dry-run previews without deleting
    dry_purge = dd.run_purge(manifest, dry_run=True, quiet=True)
    assert dry_purge["executed"] is False
    assert dry_purge["would_delete_count"] == 1
    assert dry_purge["deleted_count"] == 0
    assert Path(q_res["quarantine_dir"]).exists()

    # Actual purge clears read-only bit and deletes cleanly, removing empty custom_q dir
    purge_res = dd.run_purge(manifest, confirm_delete=run_id, quiet=True)
    assert purge_res["deleted_count"] == 1
    assert purge_res["refused_count"] == 0
    assert keeper.exists()
    assert not custom_q.exists()


def test_purge_default_hash_blocks_same_size_corruption_and_move_errors_dont_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    p1 = b"AAAA_SAME_SIZE_" * 100
    p2 = b"BBBB_SAME_SIZE_" * 100
    k1 = write_bytes(root / "DCIM" / "f1.jpg", p1)
    write_bytes(root / "dump" / "f1.jpg", p1)
    k2 = write_bytes(root / "DCIM" / "f2.jpg", p2)
    write_bytes(root / "dump" / "f2.jpg", p2)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("action_plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)

    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    manifest = Path(q_res["manifest_jsonl"])
    run_id = q_res["run_id"]
    q_dir = Path(q_res["quarantine_dir"])

    # Corrupt k1 in-place with SAME byte size -> default purge (verify_keepers_hash=True) MUST refuse!
    k1.write_bytes(b"ZZZZ_SAME_SIZE_" * 100)
    # Corrupt quarantined f2 in-place with SAME byte size -> purge MUST also refuse!
    (q_dir / "dump" / "f2.jpg").write_bytes(b"YYYY_SAME_SIZE_" * 100)

    purge_res = dd.run_purge(manifest, confirm_delete=run_id, quiet=True)
    assert purge_res["deleted_count"] == 0
    assert purge_res["refused_count"] == 2
    assert (q_dir / "dump" / "f1.jpg").exists()
    assert (q_dir / "dump" / "f2.jpg").exists()
    assert k2.exists()

    # Restore dry-run accurately reports disk state when files exist vs already restored
    r_dry = dd.run_restore(manifest, execute=False, quiet=True)
    assert r_dry["candidate_count"] == 2
    assert r_dry["restorable_count"] == 2
    assert r_dry["missing_in_quarantine"] == 0

    # Simulate locked file error on os.rename during quarantine -> does not crash batch
    p3 = b"LOCKED_TEST_" * 100
    write_bytes(root / "DCIM" / "lock1.jpg", p3)
    d_lock1 = write_bytes(root / "dump" / "lock1.jpg", p3)
    p4 = b"UNLOCKED_TEST_" * 100
    write_bytes(root / "DCIM" / "lock2.jpg", p4)
    d_lock2 = write_bytes(root / "dump" / "lock2.jpg", p4)

    _, scan2 = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan2 = scan2.with_name("plan2.json")
    dd.run_choose(scan2, plan2, auto_default=True)

    real_rename = os.rename

    def flaky_rename(src: str, dst: str) -> None:
        if dd.norm_path(src) == dd.norm_path(str(d_lock1)):
            raise PermissionError("Simulated file lock")
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", flaky_rename)
    q_res2 = dd.run_quarantine(plan2, execute=True, quiet=True)
    assert q_res2["moved_count"] == 1
    assert q_res2["skipped_move_error"] == 1
    assert d_lock1.exists()
    assert not d_lock2.exists()


def test_disallowed_win_attrs_fail_closed_in_live_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload = b"REPARSE_TEST_" * 100
    write_bytes(root / "DCIM" / "r.mp4", payload)
    dup = write_bytes(root / "dump" / "r.mp4", payload)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)

    # Simulate GetFileAttributesW failure (INVALID_FILE_ATTRIBUTES) on dup during quarantine
    orig_attrs = dd.get_win_file_attributes

    def fail_attrs(p: str) -> int:
        if dd.norm_path(p) == dd.norm_path(str(dup)):
            return dd.INVALID_FILE_ATTRIBUTES
        return orig_attrs(p)

    monkeypatch.setattr(dd, "get_win_file_attributes", fail_attrs)
    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    assert q_res["moved_count"] == 0
    assert q_res["skipped_live_mismatch"] == 1
    assert dup.exists()


def test_purge_blocks_hash_bypass_missing_prot_and_samefile(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload = b"PURGE_HARDENING_" * 150
    keeper = write_bytes(root / "DCIM" / "k.mp4", payload)
    write_bytes(root / "dump" / "k.mp4", payload)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)
    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    manifest = Path(q_res["manifest_jsonl"])
    run_id = q_res["run_id"]

    # 1. Code-level verify_keepers_hash=False must raise SafetyError
    with pytest.raises(dd.SafetyError):
        dd.run_purge(manifest, confirm_delete=run_id, verify_keepers_hash=False, quiet=True)

    # 2. CLI --skip-keeper-hash is removed / rejected
    with pytest.raises(SystemExit):
        dd.build_parser().parse_args(["purge", "--manifest", str(manifest), "--skip-keeper-hash"])

    # 3. Tampered manifest with protected_roots=[] and Grad Video target is blocked by default protection
    rec = dd.load_manifest_records(manifest)[0]
    gv_file = write_bytes(root / "Grad Video" / "protected.mp4", payload)
    gv_run_dir = root / "Grad Video" / run_id
    gv_run_dir.mkdir(parents=True, exist_ok=True)
    gv_target = gv_run_dir / "protected.mp4"
    gv_target.write_bytes(payload)
    bad_rec = dict(rec)
    bad_rec["protected_roots"] = []
    bad_rec["quarantine_root"] = str(root / "Grad Video")
    bad_rec["quarantine_run_dir"] = str(gv_run_dir)
    bad_rec["quarantine_path"] = str(gv_target)
    bad_manifest = manifest.with_name("bad_prot.jsonl")
    bad_manifest.write_text(json.dumps(bad_rec) + "\n", encoding="utf-8")
    with pytest.raises(dd.SafetyError):
        dd.run_purge(bad_manifest, confirm_delete=run_id, quiet=True)
    assert gv_target.exists() and gv_file.exists()

    # 4. Tampered manifest with size=0 or invalid sha256 raises SafetyError
    zero_rec = dict(rec, size=0)
    zero_manifest = manifest.with_name("zero.jsonl")
    zero_manifest.write_text(json.dumps(zero_rec) + "\n", encoding="utf-8")
    with pytest.raises(dd.SafetyError):
        dd.run_purge(zero_manifest, confirm_delete=run_id, quiet=True)

    # 5. Hardlink between keeper and quarantine path refuses purge (does not delete last physical copy)
    hl_keeper = root / "DCIM" / "hl_keeper.mp4"
    os.link(dd.win_long_path(rec["quarantine_path"]), dd.win_long_path(str(hl_keeper)))
    hl_rec = dict(rec, keeper_path=str(hl_keeper))
    hl_manifest = manifest.with_name("hl_purge.jsonl")
    hl_manifest.write_text(json.dumps(hl_rec) + "\n", encoding="utf-8")
    hl_res = dd.run_purge(hl_manifest, confirm_delete=run_id, quiet=True)
    assert hl_res["deleted_count"] == 0
    assert hl_res["refused_count"] == 1
    assert Path(rec["quarantine_path"]).exists()
    assert hl_keeper.exists()
    assert keeper.exists()


def test_cloud_sync_folders_markers_docs_and_placeholders_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload = b"CLOUD_GUARD_DATA_" * 150
    write_bytes(root / "DCIM" / "clip.mp4", payload)

    # Cloud-sync named dirs, marker files/dirs, and Google Drive stubs must all be skipped
    write_bytes(root / "Google Drive" / "clip.mp4", payload)
    write_bytes(root / "OneDrive" / "clip.mp4", payload)
    write_bytes(root / "SyncedCustom" / ".849C9593-D756-4E56-8D6E-42412F2A70FD", b"MARKER")
    write_bytes(root / "SyncedCustom" / "clip.mp4", payload)
    write_bytes(root / "DropboxCustom" / ".dropbox", b"MARKER")
    write_bytes(root / "DropboxCustom" / "clip.mp4", payload)
    write_bytes(root / "GDocsDir" / "notes.gdoc", b'{"url":"https://docs.google.com"}')
    write_bytes(root / "GDocsDir" / "clip.mp4", payload)

    # Cloud placeholder attribute (FILE_ATTRIBUTE_OFFLINE / RECALL_ON_DATA_ACCESS)
    offline_dup = write_bytes(root / "dump" / "offline_clip.mp4", payload)
    real_dup = write_bytes(root / "dump" / "real_clip.mp4", payload)

    orig_attrs = dd.get_win_file_attributes

    def fake_cloud_attrs(p: str) -> int:
        if dd.norm_path(p) == dd.norm_path(str(offline_dup)):
            return dd.FILE_ATTRIBUTE_OFFLINE | dd.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
        return orig_attrs(p)

    monkeypatch.setattr(dd, "get_win_file_attributes", fake_cloud_attrs)

    report, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert report["stats"]["skipped_cloud_sync_dirs"] == 5
    assert report["stats"]["skipped_cloud_placeholders"] == 1
    assert report["stats"]["verified_duplicate_sets"] == 1
    found_names = {Path(f["path"]).name for f in report["overlap_groups"][0]["sets"][0]["files"]}
    assert found_names == {"clip.mp4", "real_clip.mp4"}

    # Scanning a cloud-sync root directly must raise SafetyError
    with pytest.raises(dd.SafetyError):
        dd.run_scan(str(root / "SyncedCustom"), protected, reports, use_cache=False, quiet=True)

    # Tampered plan pointing into a cloud-synced folder must raise SafetyError
    plan_path = scan_json.with_name("plan.json")
    plan = dd.run_choose(scan_json, plan_path, auto_default=True)
    plan["actions"][0]["duplicate_path"] = str(root / "Google Drive" / "clip.mp4")
    tampered_plan = scan_json.with_name("cloud_tampered.json")
    tampered_plan.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(dd.SafetyError):
        dd.run_quarantine(tampered_plan, execute=True, quiet=True)
    assert (root / "Google Drive" / "clip.mp4").exists()


def test_long_paths_and_unicode_end_to_end(tmp_path: Path) -> None:
    root = tmp_path / "D_sim_日本語_🎬"
    reports = tmp_path / "reports_日本語"
    protected = make_protected(root)

    deep_parts = ["archive_" + ("x" * 45) for _ in range(5)]
    deep_dir = root.joinpath("dump", *deep_parts)
    os.makedirs(dd.win_long_path(str(deep_dir)), exist_ok=True)
    long_dup = deep_dir / "卒業式_クリップ_émoji_🎥.mp4"
    assert len(str(long_dup)) > 260

    payload = b"LONG_PATH_UNICODE_" * 200
    keeper = write_bytes(root / "Grad Video" / "卒業式_クリップ_émoji_🎥.mp4", payload)
    with open(dd.win_long_path(str(long_dup)), "wb") as fh:
        fh.write(payload)

    # Mixed \\?\ prefix must still match protected path
    assert dd.is_protected_path("\\\\?\\" + str(keeper), protected)

    report, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert report["stats"]["verified_duplicate_sets"] == 1

    plan_path = scan_json.with_name("plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)
    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    assert q_res["moved_count"] == 1
    assert not os.path.exists(dd.win_long_path(str(long_dup)))

    manifest = Path(q_res["manifest_jsonl"])
    r_res = dd.run_restore(manifest, execute=True, quiet=True)
    assert r_res["restored_count"] == 1
    assert os.path.exists(dd.win_long_path(str(long_dup)))

    q_res2 = dd.run_quarantine(plan_path, execute=True, quiet=True)
    p_res = dd.run_purge(Path(q_res2["manifest_jsonl"]), confirm_delete=q_res2["run_id"], quiet=True)
    assert p_res["deleted_count"] == 1
    assert keeper.exists()


def test_junction_and_reparse_ancestor_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload = b"REPARSE_ANCESTOR_" * 150
    sub_dir = root / "dump" / "sub"
    write_bytes(root / "DCIM" / "v.mp4", payload)
    dup = write_bytes(sub_dir / "v.mp4", payload)

    # Real Windows directory junction test (if running on Windows)
    if os.name == "nt":
        import subprocess

        junc_dir = root / "JunctionToGrad"
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junc_dir), str(root / "Grad Video")],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and junc_dir.exists():
            write_bytes(root / "Grad Video" / "v.mp4", payload)
            with pytest.raises(dd.SafetyError):
                dd.run_scan(str(junc_dir), protected, reports, use_cache=False, quiet=True)
            scan_rep, _ = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
            assert scan_rep["stats"]["skipped_symlinks_or_reparse"] >= 1

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)

    # Simulate ancestor dir becoming a reparse point after scan -> quarantine must skip
    orig_attrs = dd.get_win_file_attributes

    def reparse_parent(p: str) -> int:
        if dd.norm_path(p) == dd.norm_path(str(sub_dir)):
            return dd.FILE_ATTRIBUTE_REPARSE_POINT
        return orig_attrs(p)

    monkeypatch.setattr(dd, "get_win_file_attributes", reparse_parent)
    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    assert q_res["moved_count"] == 0
    assert q_res["skipped_live_mismatch"] == 1
    assert dup.exists()


def test_restore_containment_tampering_and_edge_cases(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    p1 = b"RESTORE_ONE_" * 150
    p2 = b"RESTORE_TWO_" * 150
    write_bytes(root / "DCIM" / "one.jpg", p1)
    d1 = write_bytes(root / "dump" / "one.jpg", p1)
    write_bytes(root / "DCIM" / "two.jpg", p2)
    d2 = write_bytes(root / "dump" / "two.jpg", p2)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)
    q_res = dd.run_quarantine(plan_path, execute=True, quiet=True)
    manifest = Path(q_res["manifest_jsonl"])

    # 1. Tampered quarantine_path outside quarantine raises SafetyError even in dry-run
    recs = dd.load_manifest_records(manifest)
    bad_recs = [dict(recs[0], quarantine_path=str(root / "Grad Video" / "evil.jpg"))]
    bad_manifest = manifest.with_name("bad_restore.jsonl")
    bad_manifest.write_text("\n".join(json.dumps(r) for r in bad_recs) + "\n", encoding="utf-8")
    with pytest.raises(dd.SafetyError):
        dd.run_restore(bad_manifest, execute=False, quiet=True)

    # 2. Block one.jpg by creating a file at original path, corrupt two.jpg in quarantine -> both skipped
    d1.write_bytes(b"NEW_CONTENT_AT_ORIG")
    Path(recs[1]["quarantine_path"]).write_bytes(b"CORRUPTED_Q_" * 150)
    r_res = dd.run_restore(manifest, execute=True, quiet=True)
    assert r_res["restored_count"] == 0
    assert r_res["skipped"] == 2
    assert {w["reason"] for w in r_res["warnings"]} == {
        "original_path_already_exists",
        "sha256_mismatch_in_quarantine",
    }

    # 3. Restore --filter restores only matching record cleanly
    d1.unlink()
    r_filt = dd.run_restore(manifest, execute=True, filter_substr="one.jpg", quiet=True)
    assert r_filt["restored_count"] == 1
    assert d1.read_bytes() == p1
    assert not d2.exists()


def test_hash_cache_hits_invalidation_and_stale_pruning(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    base = bytearray(b"C" * 300_000)
    base[0:10] = b"HEAD_CACHE"
    mid = (300_000 // 2) - (dd.PARTIAL_CHUNK_SIZE // 2)
    base[mid : mid + 9] = b"MID_CACHE"
    base[-10:] = b"TAIL_CACHE"
    payload = bytes(base)
    f1 = write_bytes(root / "DCIM" / "c1.mp4", payload, mtime=1_700_000_000)
    f2 = write_bytes(root / "dump" / "c1.mp4", payload, mtime=1_700_000_000)

    rep1, _ = dd.run_scan(str(root), protected, reports, use_cache=True, quiet=True)
    assert rep1["stats"]["stage3_cache_hits"] == 0
    cache_path = reports / "hash_cache.json"
    assert cache_path.exists()

    # Second scan hits cache for both files
    rep2, _ = dd.run_scan(str(root), protected, reports, use_cache=True, quiet=True)
    assert rep2["stats"]["stage3_cache_hits"] == 2

    # Modify f2 outside partial-hash windows with same size & new mtime -> passes Stage 2,
    # Stage 3 hits cache for f1 (1) and invalidates/re-hashes f2 (0 hits for f2)
    alt = bytearray(base)
    alt[80_000] = ord("Z")
    f2.write_bytes(bytes(alt))
    os.utime(f2, (1_700_000_500, 1_700_000_500))
    rep3, _ = dd.run_scan(str(root), protected, reports, use_cache=True, quiet=True)
    assert rep3["stats"]["stage3_cache_hits"] == 1
    assert rep3["stats"]["verified_duplicate_sets"] == 0

    # Delete f2 -> stale key pruned from hash_cache.json
    f2.unlink()
    dd.run_scan(str(root), protected, reports, use_cache=True, quiet=True)
    cache_data = dd.load_hash_cache(cache_path)
    assert dd.norm_path(str(f2)) not in cache_data
    assert dd.norm_path(str(f1)) in cache_data


def test_custom_quarantine_root_excludes_actions_rescan_and_cross_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"
    protected = make_protected(root)

    payload = b"CUSTOM_Q_GUARD_" * 150
    write_bytes(root / "DCIM" / "a.mp4", payload)
    write_bytes(root / "dump" / "sub" / "a.mp4", payload)

    _, scan_json = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    plan_path = scan_json.with_name("plan.json")
    dd.run_choose(scan_json, plan_path, auto_default=True)

    # Custom quarantine root enclosing a queued duplicate/keeper must be rejected
    with pytest.raises(dd.SafetyError):
        dd.run_quarantine(plan_path, quarantine_root=str(root / "dump"), execute=True, quiet=True)

    # Custom quarantine root marks directory so a second scan ignores quarantined files
    custom_q = root / "CustomQ"
    q_res = dd.run_quarantine(plan_path, quarantine_root=str(custom_q), execute=True, quiet=True)
    assert q_res["moved_count"] == 1
    assert (custom_q / dd.QUARANTINE_MARKER_FILE).exists()

    rep2, _ = dd.run_scan(str(root), protected, reports, use_cache=False, quiet=True)
    assert rep2["stats"]["verified_duplicate_sets"] == 0

    # same_volume fails closed on OSError and rejects different st_dev
    orig_stat = os.stat

    def diff_dev_stat(path: str, *args: object, **kwargs: object) -> os.stat_result:
        st = orig_stat(path, *args, **kwargs)
        if dd.norm_path(str(custom_q)) in dd.norm_path(path):
            raise OSError("Simulated stat error")
        return st

    monkeypatch.setattr(os, "stat", diff_dev_stat)
    assert dd.same_volume(str(root), str(custom_q)) is False


def test_file_level_protect_and_cli_main_entrypoint(tmp_path: Path) -> None:
    root = tmp_path / "D_sim"
    reports = tmp_path / "reports"

    payload = b"FILE_PROTECT_" * 150
    keep_special = write_bytes(root / "dump" / "special_longer_name (1).mp4", payload)
    dup_plain = write_bytes(root / "dump" / "a.mp4", payload)

    # CLI scan with file-level --protect keeps special_longer_name (1).mp4 over shorter a.mp4
    rc_scan = dd.main(
        [
            "scan",
            "--root",
            str(root),
            "--protect",
            str(keep_special),
            "--report-dir",
            str(reports),
            "--no-cache",
        ]
    )
    assert rc_scan == 0
    scan_json = dd.find_latest_scan_report(reports)
    plan_path = scan_json.with_name("action_plan.json")

    assert dd.main(["choose", "--scan", str(scan_json), "--out", str(plan_path), "--auto-default"]) == 0
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert len(plan["actions"]) == 1
    assert dd.norm_path(plan["actions"][0]["keeper_path"]) == dd.norm_path(str(keep_special))
    assert dd.norm_path(plan["actions"][0]["duplicate_path"]) == dd.norm_path(str(dup_plain))

    assert dd.main(["quarantine", "--plan", str(plan_path), "--execute"]) == 0
    manifest = next(plan_path.parent.glob("quarantine_manifest_*.jsonl"))

    # CLI purge without --confirm-delete and without --dry-run returns SafetyError exit code 2
    assert dd.main(["purge", "--manifest", str(manifest)]) == 2
    assert dd.main(["purge", "--manifest", str(manifest), "--dry-run"]) == 0
    assert dd.main(["restore", "--manifest", str(manifest), "--execute"]) == 0
    assert dup_plain.exists() and keep_special.exists()
