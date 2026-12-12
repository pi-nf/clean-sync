import ctypes
import json
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import folder_picker
import gdrive
import main


def _build_fake_com_env(
    *,
    selected_path: str = "",
    show_hr: int = 0,
    hwnd_value: int = 0x1234,
    co_init_hr: int = 0,
    co_create_hr: int = 0,
    initial_options: int = 0x1808,
):
    """Creates fake ole32/shell32/user32 + COM vtable handlers without touching real Win32 UI."""
    events = {
        "co_init": [],
        "co_uninit": 0,
        "co_create": [],
        "co_task_mem_free": [],
        "find_window": [],
        "set_options": [],
        "set_title": [],
        "set_file_types": [],
        "set_file_type_index": [],
        "set_folder": [],
        "show_hwnd": [],
        "releases": [],
    }

    dialog_token = 0xAA01
    folder_item_token = 0xBB02
    result_item_token = 0xCC03
    allocated_str_token = 0xDD04

    def _co_init(reserved, flags):
        events["co_init"].append((reserved, flags))
        return co_init_hr

    def _co_uninit():
        events["co_uninit"] += 1

    def _co_create(clsid_ptr, outer, clsctx, iid_ptr, out_ptr):
        events["co_create"].append(clsctx)
        if co_create_hr == 0:
            out_ptr._obj.value = dialog_token
        return co_create_hr

    def _co_task_mem_free(ptr):
        val = ptr.value if isinstance(ptr, ctypes.c_void_p) else ptr
        events["co_task_mem_free"].append(val)

    def _sh_create_item(path, pbc, riid, out_ptr):
        out_ptr._obj.value = folder_item_token
        return 0

    def _find_window(cls_name, title):
        events["find_window"].append((cls_name, title))
        return hwnd_value

    class _CallableNamespace(SimpleNamespace):
        def __call__(self, *args, **kwargs):
            return self._fn(*args, **kwargs)

    ole32 = SimpleNamespace(
        CoInitializeEx=_CallableNamespace(_fn=_co_init),
        CoUninitialize=_CallableNamespace(_fn=_co_uninit),
        CoCreateInstance=_CallableNamespace(_fn=_co_create),
        CoTaskMemFree=_CallableNamespace(_fn=_co_task_mem_free),
    )
    shell32 = SimpleNamespace(
        SHCreateItemFromParsingName=_CallableNamespace(_fn=_sh_create_item),
    )
    user32 = SimpleNamespace(
        FindWindowW=_CallableNamespace(_fn=_find_window),
    )
    fake_windll = SimpleNamespace(ole32=ole32, shell32=shell32, user32=user32)

    # Vtable slot dispatchers
    def _dialog_release(ptr):
        events["releases"].append(("dialog", ptr.value))
        return 0

    def _dialog_show(ptr, hwnd):
        hwnd_int = hwnd.value if isinstance(hwnd, ctypes.c_void_p) else hwnd
        events["show_hwnd"].append(hwnd_int or 0)
        return show_hr

    def _dialog_set_file_types(ptr, count, specs):
        items = [(specs[i].pszName, specs[i].pszSpec) for i in range(count)]
        events["set_file_types"].append(items)
        return 0

    def _dialog_set_file_type_index(ptr, idx):
        events["set_file_type_index"].append(idx)
        return 0

    def _dialog_set_options(ptr, opts):
        events["set_options"].append(opts)
        return 0

    def _dialog_get_options(ptr, out_opts):
        out_opts._obj.value = initial_options
        return 0

    def _dialog_set_folder(ptr, item_ptr):
        events["set_folder"].append(item_ptr.value)
        return 0

    def _dialog_set_title(ptr, title):
        events["set_title"].append(title)
        return 0

    def _dialog_get_result(ptr, out_item):
        out_item._obj.value = result_item_token
        return 0

    def _item_release(ptr):
        tag = "folder_item" if ptr.value == folder_item_token else "result_item"
        events["releases"].append((tag, ptr.value))
        return 0

    def _item_get_display_name(ptr, sigdn, out_psz):
        events["sigdn"] = sigdn
        out_psz._obj.value = allocated_str_token
        return 0

    dialog_vtable = {
        2: _dialog_release,
        3: _dialog_show,
        4: _dialog_set_file_types,
        5: _dialog_set_file_type_index,
        9: _dialog_set_options,
        10: _dialog_get_options,
        12: _dialog_set_folder,
        17: _dialog_set_title,
        20: _dialog_get_result,
    }
    item_vtable = {
        2: _item_release,
        5: _item_get_display_name,
    }

    def fake_get_vtable(com_ptr):
        if com_ptr.value == dialog_token:
            return dialog_vtable
        return item_vtable

    def fake_winfunctype(_restype, *_argtypes):
        return lambda slot_fn: slot_fn

    def fake_wstring_at(addr):
        assert addr == allocated_str_token
        return selected_path

    return events, fake_windll, fake_get_vtable, fake_winfunctype, fake_wstring_at


def test_pick_folder_native_com_success_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    init_dir = tmp_path / "init"
    target_dir = tmp_path / "chosen_backup"
    init_dir.mkdir()
    target_dir.mkdir()

    events, fake_windll, fake_vtable, fake_wft, fake_wstr = _build_fake_com_env(
        selected_path=f'  "{target_dir}"  ',
        hwnd_value=0x9876,
    )
    monkeypatch.setattr(folder_picker.ctypes, "windll", fake_windll, raising=False)
    monkeypatch.setattr(folder_picker, "_get_vtable", fake_vtable)
    monkeypatch.setattr(folder_picker, "_winfunctype", fake_wft)
    monkeypatch.setattr(folder_picker.ctypes, "wstring_at", fake_wstr)
    monkeypatch.setattr(
        folder_picker.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("Subprocess fallback must not run")),
    )

    result = folder_picker.pick_folder_native(initial_dir=str(init_dir))
    assert result == str(target_dir)
    assert events["co_init"] == [(None, folder_picker._COINIT_APARTMENTTHREADED)]
    assert events["co_uninit"] == 1
    assert events["find_window"] == [(None, "Clean Sync")]
    assert events["show_hwnd"] == [0x9876]
    opts = events["set_options"][0]
    assert opts & folder_picker._FOS_PICKFOLDERS
    assert opts & folder_picker._FOS_FORCEFILESYSTEM
    assert opts & folder_picker._FOS_PATHMUSTEXIST
    assert events["set_file_types"] == []
    assert len(events["set_folder"]) == 1
    assert events["co_task_mem_free"] == [0xDD04]
    assert ("folder_item", 0xBB02) in events["releases"]
    assert ("result_item", 0xCC03) in events["releases"]
    assert ("dialog", 0xAA01) in events["releases"]


def test_pick_folder_native_com_cancel_and_missing_owner_hwnd(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    events, fake_windll, fake_vtable, fake_wft, fake_wstr = _build_fake_com_env(
        show_hr=folder_picker._HRESULT_ERROR_CANCELLED,
        hwnd_value=0,
    )
    monkeypatch.setattr(folder_picker.ctypes, "windll", fake_windll, raising=False)
    monkeypatch.setattr(folder_picker, "_get_vtable", fake_vtable)
    monkeypatch.setattr(folder_picker, "_winfunctype", fake_wft)
    monkeypatch.setattr(folder_picker.ctypes, "wstring_at", fake_wstr)
    monkeypatch.setattr(
        folder_picker.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("Tkinter must not run on COM cancel")),
    )

    assert folder_picker.pick_folder_native() == ""
    assert events["show_hwnd"] == [0]
    assert events["co_uninit"] == 1
    assert ("dialog", 0xAA01) in events["releases"]


def test_pick_file_native_com_sets_json_filters_and_clears_pickfolders(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    creds_file = tmp_path / "credentials.json"
    creds_file.write_text('{"installed": {}}', encoding="utf-8")

    # Simulate initial dialog options having FOS_PICKFOLDERS set to confirm it gets cleared
    events, fake_windll, fake_vtable, fake_wft, fake_wstr = _build_fake_com_env(
        selected_path=str(creds_file),
        initial_options=0x1808 | folder_picker._FOS_PICKFOLDERS,
        hwnd_value=0,
    )
    monkeypatch.setattr(folder_picker.ctypes, "windll", fake_windll, raising=False)
    monkeypatch.setattr(folder_picker, "_get_vtable", fake_vtable)
    monkeypatch.setattr(folder_picker, "_winfunctype", fake_wft)
    monkeypatch.setattr(folder_picker.ctypes, "wstring_at", fake_wstr)

    picked = folder_picker.pick_file_native(
        title="Select Google OAuth credentials.json",
        file_filter=("JSON files", "*.json"),
        initial_dir=str(tmp_path),
    )
    assert picked == str(creds_file)
    opts = events["set_options"][0]
    assert not (opts & folder_picker._FOS_PICKFOLDERS)
    assert opts & folder_picker._FOS_FORCEFILESYSTEM
    assert opts & folder_picker._FOS_PATHMUSTEXIST
    assert opts & folder_picker._FOS_FILEMUSTEXIST
    assert events["set_title"] == ["Select Google OAuth credentials.json"]
    assert events["set_file_types"] == [[("JSON files", "*.json")]]
    assert events["set_file_type_index"] == [1]


def test_run_com_dialog_sta_uses_dedicated_worker_thread(monkeypatch):
    main_tid = threading.get_ident()
    seen_threads = []

    def fake_show(**_kwargs):
        seen_threads.append((threading.get_ident(), threading.current_thread().name))
        return ""

    monkeypatch.setattr(folder_picker, "_show_com_file_open_dialog", fake_show)
    handled, path = folder_picker._run_com_dialog_sta(
        pick_folders=True,
        title="Test",
        file_filters=(),
        initial_dir="",
    )
    assert handled is True
    assert path == ""
    assert len(seen_threads) == 1
    assert seen_threads[0][0] != main_tid
    assert seen_threads[0][1] == "CleanSyncFileDialogSTA"


def test_com_failure_falls_back_to_hidden_tkinter_no_powershell(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    backup_dir = tmp_path / "fallback_dir"
    backup_dir.mkdir()

    events, fake_windll, fake_vtable, fake_wft, fake_wstr = _build_fake_com_env(
        co_create_hr=-2147467259,  # E_FAIL
    )
    monkeypatch.setattr(folder_picker.ctypes, "windll", fake_windll, raising=False)
    monkeypatch.setattr(folder_picker, "_get_vtable", fake_vtable)
    monkeypatch.setattr(folder_picker, "_winfunctype", fake_wft)
    monkeypatch.setattr(folder_picker.ctypes, "wstring_at", fake_wstr)

    captured_calls = []

    def fake_run(cmd, *args, **kwargs):
        captured_calls.append((cmd, kwargs))
        assert cmd[0] == sys.executable
        assert "powershell" not in " ".join(cmd).lower()
        assert kwargs.get("creationflags") == folder_picker._CREATE_NO_WINDOW
        assert kwargs["env"]["PICKER_MODE"] == "folder"
        return subprocess.CompletedProcess(cmd, returncode=0, stdout=f'"{backup_dir}"\n', stderr="")

    monkeypatch.setattr(folder_picker.subprocess, "run", fake_run)
    assert folder_picker.pick_folder_native(initial_dir=str(tmp_path / "does_not_exist")) == str(backup_dir)
    assert len(captured_calls) == 1
    assert captured_calls[0][1]["env"]["PICKER_INIT_DIR"] == ""
    assert events["co_uninit"] == 1


def test_non_windows_fallback_and_path_normalization(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    target_file = tmp_path / "creds.json"
    target_file.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        folder_picker,
        "_run_com_dialog_sta",
        lambda **_k: (_ for _ in ()).throw(AssertionError("COM must not run on non-Windows")),
    )

    captured_calls = []

    def fake_run(cmd, *args, **kwargs):
        captured_calls.append((cmd, kwargs))
        assert kwargs.get("creationflags") == 0
        assert kwargs["env"]["PICKER_MODE"] == "file"
        assert json.loads(kwargs["env"]["PICKER_FILE_FILTERS"]) == [["JSON files", "*.json"]]
        return subprocess.CompletedProcess(cmd, returncode=0, stdout=f"  '{target_file}'  \n", stderr="")

    monkeypatch.setattr(folder_picker.subprocess, "run", fake_run)
    picked = folder_picker.pick_file_native(
        title="Pick JSON",
        file_filter=("JSON files", "*.json"),
        initial_dir=f'"{tmp_path}"',
    )
    assert picked == str(target_file)
    assert len(captured_calls) == 1
    assert captured_calls[0][1]["env"]["PICKER_INIT_DIR"] == str(tmp_path)


def test_gdrive_import_credentials_uses_pick_file_native(isolated_env, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    creds_src = isolated_env["tmp_path"] / "oauth_client.json"
    creds_src.write_text(
        json.dumps({"installed": {"client_id": "cid", "client_secret": "csec"}}),
        encoding="utf-8",
    )

    calls = []

    def fake_pick_file(title="", file_filter=("All files", "*.*"), initial_dir=""):
        calls.append((title, file_filter, initial_dir))
        return str(creds_src)

    monkeypatch.setattr(main, "pick_file_native", fake_pick_file)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("PowerShell must not be spawned")),
    )

    client = TestClient(main.app, base_url="http://127.0.0.1:8000")
    headers = {"X-App-Token": isolated_env["token"]}
    resp = client.post("/api/gdrive/import-credentials", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert len(calls) == 1
    assert any("*.json" in spec for _label, spec in calls[0][1])
    written = json.loads(open(gdrive.CREDENTIALS_PATH, "r", encoding="utf-8").read())
    assert written["installed"]["client_id"] == "cid"

    # Cancel returns clean cancelled=True without raising
    monkeypatch.setattr(main, "pick_file_native", lambda **_k: "")
    resp_cancel = client.post("/api/gdrive/import-credentials", headers=headers)
    assert resp_cancel.status_code == 200
    assert resp_cancel.json()["cancelled"] is True
    assert resp_cancel.json()["success"] is False

    # Non-Windows still requires json_content
    monkeypatch.setattr(sys, "platform", "linux")
    resp_linux = client.post("/api/gdrive/import-credentials", headers=headers)
    assert resp_linux.status_code == 400
