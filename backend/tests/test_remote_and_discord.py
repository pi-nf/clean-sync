import json
import time
import urllib.error
import urllib.request

from fastapi.testclient import TestClient

import database
import discord_notifier
import main
import remote_monitor


def _http_get(url: str, headers=None, method: str = "GET"):
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), err.read().decode("utf-8", errors="replace")


def test_remote_status_token_auto_generated_and_rotated(isolated_env):
    token_1 = database.get_remote_status_token()
    assert isinstance(token_1, str) and len(token_1) >= 24

    client = TestClient(main.app)
    headers = {"X-App-Token": isolated_env["token"], "Host": "127.0.0.1:8000"}

    info_resp = client.get("/api/remote/info", headers=headers)
    assert info_resp.status_code == 200
    assert info_resp.json()["token"] == token_1

    rot_resp = client.post("/api/remote/regenerate-token", headers=headers)
    assert rot_resp.status_code == 200
    token_2 = rot_resp.json()["token"]
    assert token_2 != token_1
    assert database.get_remote_status_token() == token_2


def test_remote_monitor_server_read_only_auth_and_sanitization(isolated_env):
    secret_tok = database.get_remote_status_token()
    raw_dir = str(isolated_env["tmp_path"] / "sensitive_local_dir")
    main.job_manager.try_acquire(
        "smart_sync",
        "Smart Upload",
        target_path=raw_dir,
        source_label="OsmoNano (E:\\)",
    )
    main.job_manager.update_progress(
        {
            "type": "smart_sync_progress",
            "percent": 42.5,
            "speed_mb_s": 18.4,
            "eta_seconds": 95,
            "current": 3,
            "total": 10,
            "copied_bytes": 300_000_000,
            "total_bytes": 1_000_000_000,
            "current_file": r"E:\DCIM\DJI_001\DJI_0042.MP4",
            "phase": "Uploading to Google Drive",
            "source_label": "OsmoNano (E:\\)",
        },
        job_type="smart_sync",
    )

    srv = remote_monitor.RemoteMonitorServer(
        status_provider=main.build_remote_status_payload,
        token_provider=database.get_remote_status_token,
    )
    try:
        info = srv.start(port=0, bind_host="127.0.0.1")
        assert info["running"] is True
        base = f"http://127.0.0.1:{info['port']}"

        # 1. Missing or invalid token rejected
        code, _, _ = _http_get(f"{base}/api/remote/status")
        assert code == 401
        code, _, _ = _http_get(
            f"{base}/api/remote/status",
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert code == 401

        # 2. Bearer header and ?token= query accepted with sanitized payload
        for url, hdrs in (
            (f"{base}/api/remote/status", {"Authorization": f"Bearer {secret_tok}"}),
            (f"{base}/api/remote/status?token={secret_tok}", {}),
        ):
            code, resp_hdrs, body = _http_get(url, headers=hdrs)
            assert code == 200
            assert "no-store" in resp_hdrs.get("Cache-Control", "").lower()
            data = json.loads(body)
            assert data["busy"] is True
            assert data["has_active_transfers"] is True
            assert data["aggregate_percent"] == 42.5
            assert len(data["active_jobs"]) == 1
            job = data["active_jobs"][0]
            assert job["current_file"] == "DJI_0042.MP4"
            assert "target_path" not in job
            assert "source_path" not in job
            assert "destination" not in job
            assert str(isolated_env["tmp_path"]) not in body
            if data["local_save_storage"]:
                assert "path" not in data["local_save_storage"]

        # 3. Mutating methods and destructive routes rejected
        code, _, _ = _http_get(
            f"{base}/api/remote/status",
            headers={"Authorization": f"Bearer {secret_tok}"},
            method="POST",
        )
        assert code == 405
        code, _, _ = _http_get(
            f"{base}/api/actions/delete-from-card",
            headers={"Authorization": f"Bearer {secret_tok}"},
        )
        assert code == 404

        # 4. Mobile dashboard HTML served without embedding the secret token
        for page_path in ("/", "/remote"):
            code, resp_hdrs, html = _http_get(f"{base}{page_path}")
            assert code == 200
            assert "text/html" in resp_hdrs.get("Content-Type", "").lower()
            assert "no-store" in resp_hdrs.get("Cache-Control", "").lower()
            assert "Clean Sync" in html
            assert secret_tok not in html
    finally:
        srv.stop()
        main.job_manager.release()


def test_discord_validation_and_live_editing_lifecycle(isolated_env):
    # Validation checks
    valid_url = "https://discord.com/api/webhooks/123456789012345678/abcDEF_token-123"
    assert discord_notifier.validate_discord_webhook_url(valid_url) == valid_url
    assert discord_notifier.validate_discord_user_id("123456789012345678") == "123456789012345678"
    assert discord_notifier.validate_discord_webhook_url("") == ""
    assert discord_notifier.validate_discord_user_id("") == ""

    for bad_url in (
        "http://discord.com/api/webhooks/123/abc",
        "https://example.com/api/webhooks/123/abc",
        "https://discord.com/not-a-webhook",
    ):
        try:
            discord_notifier.validate_discord_webhook_url(bad_url)
            assert False, f"Expected ValueError for {bad_url}"
        except ValueError:
            pass

    for bad_uid in ("abc", "12345", "1234567890123456789012345"):
        try:
            discord_notifier.validate_discord_user_id(bad_uid)
            assert False, f"Expected ValueError for {bad_uid}"
        except ValueError:
            pass

    class _FakeResp:
        def __init__(self, status_code=200, payload=None, text=""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

    calls = []

    def fake_post(url, json=None, timeout=None):  # noqa: A002
        calls.append(("POST", url, json))
        return _FakeResp(200, {"id": "msg-999"})

    def fake_patch(url, json=None, timeout=None):  # noqa: A002
        calls.append(("PATCH", url, json))
        return _FakeResp(200, {"id": "msg-999"})

    notifier = discord_notifier.DiscordNotifier(
        settings_provider=lambda: (True, valid_url, "123456789012345678"),
        min_update_interval_s=1.0,
        http_post=fake_post,
        http_patch=fake_patch,
    )
    try:
        notifier.notify_job_started("job-1", "smart_sync", "OsmoNano (E:\\)")
        time.sleep(0.15)
        assert len(calls) == 1
        assert calls[0][0] == "POST"
        assert calls[0][1] == f"{valid_url}?wait=true"

        # Immediately trigger rapid progress -> debounced at 1.0s
        notifier.notify_job_progress(
            "job-1",
            "smart_sync",
            "OsmoNano (E:\\)",
            {"percent": 15.0, "speed_mb_s": 22.0, "current": 1, "total": 5, "current_file": "E:\\CLIP1.MP4"},
        )
        time.sleep(0.1)
        assert len(calls) == 1  # debounced

        # Wait past min_update_interval_s and send another progress -> PATCHes existing message
        time.sleep(1.05)
        notifier.notify_job_progress(
            "job-1",
            "smart_sync",
            "OsmoNano (E:\\)",
            {"percent": 65.0, "speed_mb_s": 25.0, "current": 3, "total": 5, "current_file": "E:\\CLIP3.MP4"},
        )
        time.sleep(0.15)
        assert len(calls) == 2
        assert calls[1][0] == "PATCH"
        assert calls[1][1] == f"{valid_url}/messages/msg-999"

        # Finish triggers final PATCH + <@user_id> completion ping
        notifier.notify_job_finished("job-1", "smart_sync", "OsmoNano (E:\\)", "completed", "Uploaded 5 file(s)")
        time.sleep(0.2)
        assert len(calls) == 4
        assert calls[2][0] == "PATCH"
        assert calls[2][1] == f"{valid_url}/messages/msg-999"
        assert calls[3][0] == "POST"
        assert calls[3][1] == valid_url
        assert "<@123456789012345678>" in calls[3][2]["content"]
    finally:
        notifier.stop()


def test_settings_endpoint_validates_remote_and_discord_fields(isolated_env):
    client = TestClient(main.app)
    headers = {"X-App-Token": isolated_env["token"], "Host": "127.0.0.1:8000"}

    bad_wh = client.post(
        "/api/settings",
        headers=headers,
        json={"discord_webhook_url": "https://evil.example/api/webhooks/1/2"},
    )
    assert bad_wh.status_code == 400

    bad_uid = client.post(
        "/api/settings",
        headers=headers,
        json={"discord_mention_user_id": "not-a-snowflake"},
    )
    assert bad_uid.status_code == 400

    bad_port = client.post(
        "/api/settings",
        headers=headers,
        json={"remote_monitor_port": 80},
    )
    assert bad_port.status_code == 400

    valid_wh = "https://discord.com/api/webhooks/987654321098765432/token_xyz"
    ok_resp = client.post(
        "/api/settings",
        headers=headers,
        json={
            "remote_monitor_port": 8766,
            "discord_notify_enabled": "true",
            "discord_webhook_url": valid_wh,
            "discord_mention_user_id": "123456789012345678",
        },
    )
    assert ok_resp.status_code == 200
    saved = ok_resp.json()["settings"]
    assert saved["remote_monitor_port"] == "8766"
    assert saved["discord_notify_enabled"] == "true"
    assert saved["discord_webhook_url"] == valid_wh
    assert saved["discord_mention_user_id"] == "123456789012345678"
