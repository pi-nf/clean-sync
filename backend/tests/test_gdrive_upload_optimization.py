import hashlib
import json
import os
from unittest.mock import MagicMock

import requests

import database
import gdrive
import scanner
from conftest import write_media_file


class _DummyCreds:
    expired = False
    refresh_token = "refresh-tok"
    token = "access-tok"

    def refresh(self, _req):
        self.token = "refreshed-tok"


class _FakeResponse:
    def __init__(self, status_code: int, json_data=None, headers=None, text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.headers = headers or {}
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")

    def json(self):
        return self._json_data


def _read_all_from_reader(reader) -> bytes:
    chunks = []
    while True:
        chunk = reader.read(128 * 1024)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _setup_drive_mocks(monkeypatch, existing_files_list=None, query_capture=None):
    database.set_gdrive_save_folder_id("folder123")
    monkeypatch.setattr(gdrive, "get_drive_credentials", lambda: _DummyCreds())

    mock_service = MagicMock()

    def _list_impl(**kwargs):
        if query_capture is not None:
            query_capture.append(kwargs.get("q", ""))
        m = MagicMock()
        m.execute.return_value = {"files": list(existing_files_list or [])}
        return m

    mock_service.files.return_value.list.side_effect = _list_impl
    monkeypatch.setattr(gdrive, "build", lambda *args, **kwargs: mock_service)
    return mock_service


def test_small_file_uses_multipart_upload_and_verifies_md5(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    payload = os.urandom(4096)
    img_path = card_dir / "DCIM" / "100EOSR5" / "SMALL_01.JPG"
    expected_md5 = write_media_file(img_path, payload)

    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")
    _setup_drive_mocks(monkeypatch)

    captured_posts = []
    captured_puts = []

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            body = _read_all_from_reader(data) if hasattr(data, "read") else data
            captured_posts.append({"url": url, "headers": dict(headers or {}), "body": body})
            return _FakeResponse(
                200,
                {
                    "id": "drv_small_1",
                    "name": "SMALL_01.JPG",
                    "size": str(len(payload)),
                    "md5Checksum": expected_md5,
                    "webViewLink": "https://drive.google.com/file/d/drv_small_1/view",
                    "modifiedTime": "2026-12-03T00:00:00Z",
                },
            )

        def put(self, *args, **kwargs):
            captured_puts.append(args)
            raise AssertionError("Multipart upload should not issue PUT requests")

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res["uploaded_count"] == 1
    assert res["total_files"] == 1
    assert res["uploaded_bytes"] == len(payload)
    assert res["errors"] == []
    assert len(captured_puts) == 0
    assert len(captured_posts) == 1

    post = captured_posts[0]
    assert "uploadType=multipart" in post["url"]
    ct = post["headers"]["Content-Type"]
    assert ct.startswith("multipart/related; boundary=")
    boundary = ct.split("boundary=")[1].encode("utf-8")
    assert int(post["headers"]["Content-Length"]) == len(post["body"])

    # Verify multipart parts contain JSON metadata and exact binary payload
    parts = post["body"].split(b"--" + boundary)
    assert len(parts) >= 4  # preamble, metadata part, media part, closing "--\r\n"
    meta_raw = parts[1].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
    meta = json.loads(meta_raw.decode("utf-8"))
    assert meta == {"name": "SMALL_01.JPG", "parents": ["folder123"]}
    media_raw = parts[2].split(b"\r\n\r\n", 1)[1][:-2]  # strip trailing CRLF before boundary
    assert media_raw == payload

    rows = database.get_card_files_list(str(card_dir))
    assert len(rows) == 1
    assert rows[0]["gdrive_status"] == "MATCHED"
    assert rows[0]["gdrive_id"] == "drv_small_1"
    assert rows[0]["overall_status"] == "CLOUD_ONLY"


def test_large_file_chunked_resumable_recovers_from_mid_transfer_drop(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 64 * 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 256 * 1024)
    monkeypatch.setattr(gdrive, "RESUMABLE_CHUNK_SIZE", 256 * 1024)
    monkeypatch.setattr(gdrive.time, "sleep", lambda _s: None)

    total_size = 640 * 1024  # 256K + 256K + 128K = 3 chunks
    payload = os.urandom(total_size)
    vid_path = card_dir / "DCIM" / "100EOSR5" / "LARGE_01.MP4"
    expected_md5 = write_media_file(vid_path, payload)

    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")
    _setup_drive_mocks(monkeypatch)

    init_calls = []
    put_ranges = []
    server_buf = bytearray()
    chunk2_drop_done = False

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            init_calls.append(url)
            return _FakeResponse(200, {}, headers={"Location": "https://upload.example/resumable/sess1"})

        def put(self, url, headers=None, data=None, timeout=None, allow_redirects=None):
            nonlocal chunk2_drop_done
            assert url == "https://upload.example/resumable/sess1"
            assert allow_redirects is False
            cr = headers["Content-Range"]
            put_ranges.append(cr)

            if cr == f"bytes */{total_size}":
                assert len(server_buf) == 256 * 1024
                return _FakeResponse(308, headers={"Range": f"bytes=0-{len(server_buf) - 1}"})

            if cr == f"bytes 262144-524287/{total_size}" and not chunk2_drop_done:
                chunk2_drop_done = True
                # Read partial stream then drop socket before server commits chunk 2
                data.read(64 * 1024)
                raise requests.ConnectionError("Simulated mid-chunk TCP reset")

            chunk_bytes = _read_all_from_reader(data)
            start_end = cr.split("bytes ")[1].split("/")[0]
            start_b, end_b = (int(x) for x in start_end.split("-"))
            assert start_b == len(server_buf)
            assert len(chunk_bytes) == (end_b - start_b + 1)
            server_buf.extend(chunk_bytes)

            if len(server_buf) < total_size:
                return _FakeResponse(308, headers={"Range": f"bytes=0-{len(server_buf) - 1}"})

            return _FakeResponse(
                200,
                {
                    "id": "drv_large_1",
                    "name": "LARGE_01.MP4",
                    "size": str(len(server_buf)),
                    "md5Checksum": hashlib.md5(server_buf).hexdigest(),
                    "webViewLink": "https://drive.google.com/file/d/drv_large_1/view",
                    "modifiedTime": "2026-12-03T00:00:00Z",
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    progress_events = []
    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir), progress_callback=progress_events.append)
    assert res["uploaded_count"] == 1
    assert res["uploaded_bytes"] == total_size
    assert res["errors"] == []
    assert len(init_calls) == 1  # Never restarted session from byte 0
    assert bytes(server_buf) == payload
    assert hashlib.md5(server_buf).hexdigest() == expected_md5
    assert f"bytes */{total_size}" in put_ranges


def test_chunked_resumable_partial_commit_308_recomputes_exact_md5(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    monkeypatch.setattr(gdrive, "MULTIPART_MAX_BYTES", 64 * 1024)
    monkeypatch.setattr(gdrive, "CHUNKED_RESUMABLE_THRESHOLD", 256 * 1024)
    monkeypatch.setattr(gdrive, "RESUMABLE_CHUNK_SIZE", 512 * 1024)

    total_size = 768 * 1024
    payload = os.urandom(total_size)
    vid_path = card_dir / "DCIM" / "100EOSR5" / "PARTIAL_308.MP4"
    expected_md5 = write_media_file(vid_path, payload)

    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")
    _setup_drive_mocks(monkeypatch)

    server_buf = bytearray()
    partial_triggered = False

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            return _FakeResponse(200, {}, headers={"Location": "https://upload.example/resumable/partial"})

        def put(self, url, headers=None, data=None, timeout=None, allow_redirects=None):
            nonlocal partial_triggered
            chunk_bytes = _read_all_from_reader(data)
            cr = headers["Content-Range"]
            start_b = int(cr.split("bytes ")[1].split("-")[0])
            assert start_b == len(server_buf)

            if not partial_triggered:
                partial_triggered = True
                # Commit only the first 256 KB of the 512 KB chunk
                committed = 256 * 1024
                server_buf.extend(chunk_bytes[:committed])
                return _FakeResponse(308, headers={"Range": f"bytes=0-{len(server_buf) - 1}"})

            server_buf.extend(chunk_bytes)
            if len(server_buf) < total_size:
                return _FakeResponse(308, headers={"Range": f"bytes=0-{len(server_buf) - 1}"})
            return _FakeResponse(
                200,
                {
                    "id": "drv_partial_1",
                    "name": "PARTIAL_308.MP4",
                    "size": str(len(server_buf)),
                    "md5Checksum": hashlib.md5(server_buf).hexdigest(),
                    "webViewLink": "https://drive.google.com/file/d/drv_partial_1/view",
                    "modifiedTime": "2026-12-03T00:00:00Z",
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res["uploaded_count"] == 1
    assert res["errors"] == []
    assert bytes(server_buf) == payload
    assert hashlib.md5(server_buf).hexdigest() == expected_md5


def test_non_retryable_403_storage_quota_fails_fast_and_429_retries(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    monkeypatch.setattr(gdrive.time, "sleep", lambda _s: None)

    p1 = card_dir / "DCIM" / "100EOSR5" / "QUOTA_FAIL.JPG"
    write_media_file(p1, b"quota-fail-" + b"a" * 2048)
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")
    _setup_drive_mocks(monkeypatch)

    post_attempts = []

    class _QuotaFailSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            _read_all_from_reader(data)
            post_attempts.append(url)
            return _FakeResponse(
                403,
                {"error": {"errors": [{"reason": "storageQuotaExceeded"}]}},
                text='{"error":{"errors":[{"reason":"storageQuotaExceeded"}]}}',
            )

    monkeypatch.setattr(gdrive.requests, "Session", _QuotaFailSession)
    res_fail = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res_fail["uploaded_count"] == 0
    assert len(res_fail["errors"]) == 1
    assert len(post_attempts) == 1  # Must not waste retries on storageQuotaExceeded

    # Now test 429 with Retry-After retrying and succeeding on attempt 2
    payload = p1.read_bytes()
    expected_md5 = hashlib.md5(payload).hexdigest()
    retry_attempts = []

    class _Retry429Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            _read_all_from_reader(data)
            retry_attempts.append(url)
            if len(retry_attempts) == 1:
                return _FakeResponse(429, headers={"Retry-After": "1"}, text="rate limit")
            return _FakeResponse(
                200,
                {
                    "id": "drv_retry_ok",
                    "name": "QUOTA_FAIL.JPG",
                    "size": str(len(payload)),
                    "md5Checksum": expected_md5,
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _Retry429Session)
    res_ok = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res_ok["uploaded_count"] == 1
    assert res_ok["errors"] == []
    assert len(retry_attempts) == 2


def test_targeted_duplicate_query_and_parallel_unhashed_duplicate_skip(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))

    dup_payload = b"existing-cloud-copy-" + b"z" * 4096
    new_payload = b"brand-new-upload-" + b"y" * 4096
    dup_path = card_dir / "DCIM" / "100EOSR5" / "DUP'1.JPG"
    new_path = card_dir / "DCIM" / "100EOSR5" / "NEW_02.JPG"
    dup_md5 = write_media_file(dup_path, dup_payload)
    new_md5 = write_media_file(new_path, new_payload)

    # Scan in filename_and_size mode so md5 is initially None in card_files_cache
    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="filename_and_size")

    queries = []
    remote_existing = [
        {
            "id": "drv_existing_1",
            "name": "DUP'1.JPG",
            "size": str(len(dup_payload)),
            "md5Checksum": dup_md5,
            "webViewLink": "https://drive.google.com/file/d/drv_existing_1/view",
            "modifiedTime": "2026-12-03T00:00:00Z",
        }
    ]
    _setup_drive_mocks(monkeypatch, existing_files_list=remote_existing, query_capture=queries)

    uploaded_names = []

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            body = _read_all_from_reader(data)
            assert b"DUP'1.JPG" not in body
            uploaded_names.append("NEW_02.JPG")
            return _FakeResponse(
                200,
                {
                    "id": "drv_new_2",
                    "name": "NEW_02.JPG",
                    "size": str(len(new_payload)),
                    "md5Checksum": new_md5,
                },
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res["uploaded_count"] == 2
    assert res["total_files"] == 2
    assert res["uploaded_bytes"] == len(dup_payload) + len(new_payload)
    assert res["errors"] == []
    assert uploaded_names == ["NEW_02.JPG"]

    # Targeted query must filter by escaped names instead of listing the entire folder
    assert len(queries) == 1
    assert "name = 'DUP\\'1.JPG'" in queries[0]
    assert "name = 'NEW_02.JPG'" in queries[0]


def test_lpt_largest_first_order_and_dynamic_local_copy_recheck(isolated_env, monkeypatch):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])
    database.set_setting("cfx_path", str(card_dir))
    database.set_setting("gdrive_upload_workers", 1)

    small_payload = b"small-" + b"1" * 2048
    big_payload = b"big-" + b"2" * 16384
    small_card = card_dir / "DCIM" / "100EOSR5" / "AAA_SMALL.JPG"
    big_card = card_dir / "DCIM" / "100EOSR5" / "ZZZ_BIG.JPG"
    small_md5 = write_media_file(small_card, small_payload)
    big_md5 = write_media_file(big_card, big_payload)

    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="md5")

    # Simulate concurrent local copy finishing AAA_SMALL.JPG after scan started
    local_small = backup_dir / "DCIM" / "100EOSR5" / "AAA_SMALL.JPG"
    write_media_file(local_small, small_payload)
    database.update_card_file_status(
        rel_path="DCIM/100EOSR5/AAA_SMALL.JPG",
        card_path=str(card_dir),
        local_status="MATCHED",
        local_path=str(local_small),
        local_md5=small_md5,
    )

    assert gdrive.get_verified_local_copy_path(
        database.get_card_files_list(str(card_dir))[0]["id"],
        str(small_card),
        len(small_payload),
    ) == str(local_small)

    _setup_drive_mocks(monkeypatch)
    upload_order = []
    opened_paths = []
    real_open = open

    def _tracking_open(path, *args, **kwargs):
        if os.path.normpath(str(path)) in (
            os.path.normpath(str(big_card)),
            os.path.normpath(str(local_small)),
            os.path.normpath(str(small_card)),
        ):
            opened_paths.append(os.path.normpath(str(path)))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _tracking_open)

    class _FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def mount(self, _prefix, _adapter):
            pass

        def post(self, url, headers=None, data=None, timeout=None):
            body = _read_all_from_reader(data)
            if b"ZZZ_BIG.JPG" in body:
                upload_order.append("ZZZ_BIG.JPG")
                return _FakeResponse(
                    200,
                    {"id": "drv_big", "name": "ZZZ_BIG.JPG", "size": str(len(big_payload)), "md5Checksum": big_md5},
                )
            upload_order.append("AAA_SMALL.JPG")
            return _FakeResponse(
                200,
                {"id": "drv_small", "name": "AAA_SMALL.JPG", "size": str(len(small_payload)), "md5Checksum": small_md5},
            )

    monkeypatch.setattr(gdrive.requests, "Session", _FakeSession)

    res = gdrive.upload_files_to_gdrive(card_path=str(card_dir))
    assert res["uploaded_count"] == 2
    assert res["errors"] == []
    assert upload_order == ["ZZZ_BIG.JPG", "AAA_SMALL.JPG"]
    assert os.path.normpath(str(local_small)) in opened_paths
    assert os.path.normpath(str(small_card)) not in opened_paths


def test_record_gdrive_upload_match_preserves_fully_backed_up_status(isolated_env):
    card_dir = isolated_env["card_dir"]
    backup_dir = isolated_env["backup_dir"]
    database.set_local_backup_paths([str(backup_dir)])

    p_local = card_dir / "DCIM" / "100EOSR5" / "BOTH.JPG"
    p_cloud = card_dir / "DCIM" / "100EOSR5" / "CLOUD.JPG"
    m_local = write_media_file(p_local, b"both-" + b"a" * 2048)
    m_cloud = write_media_file(p_cloud, b"cloud-" + b"b" * 2048)
    write_media_file(backup_dir / "DCIM" / "100EOSR5" / "BOTH.JPG", b"both-" + b"a" * 2048)

    scanner.scan_card_and_match(str(card_dir), [str(backup_dir)], matching_mode="md5")
    rows = {r["filename"]: r for r in database.get_card_files_list(str(card_dir))}

    updated_both = database.record_gdrive_upload_match(
        drive_id="drv_both",
        name="BOTH.JPG",
        size=len(p_local.read_bytes()),
        md5_checksum=m_local,
        mime_type="image/jpeg",
        parent_id="folder123",
        web_view_link="https://drive.google.com/file/d/drv_both/view",
        modified_time="2026-12-03T00:00:00Z",
        rel_path=rows["BOTH.JPG"]["rel_path"],
        card_path=str(card_dir),
        row_id=rows["BOTH.JPG"]["id"],
        card_md5=m_local,
    )
    assert updated_both["gdrive_status"] == "MATCHED"
    assert updated_both["overall_status"] == "FULLY_BACKED_UP"

    updated_cloud = database.record_gdrive_upload_match(
        drive_id="drv_cloud",
        name="CLOUD.JPG",
        size=len(p_cloud.read_bytes()),
        md5_checksum=m_cloud,
        mime_type="image/jpeg",
        parent_id="folder123",
        web_view_link="https://drive.google.com/file/d/drv_cloud/view",
        modified_time="2026-12-03T00:00:00Z",
        rel_path=rows["CLOUD.JPG"]["rel_path"],
        card_path=str(card_dir),
        row_id=rows["CLOUD.JPG"]["id"],
        card_md5=m_cloud,
    )
    assert updated_cloud["gdrive_status"] == "MATCHED"
    assert updated_cloud["overall_status"] == "CLOUD_ONLY"
