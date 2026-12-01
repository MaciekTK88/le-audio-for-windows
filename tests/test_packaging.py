"""The packaged app (scripts/build_app.ps1): paths, shortcuts, setup guide,
uninstall clean-up. No card, no admin rights, no real tray needed."""

import json
import sys
from pathlib import Path

from leaudio import autostart, card_mode, fetch_firmware, paths, service, setup_window, tray, uninstall


def test_app_info_only_with_the_marker(tmp_path):
    assert paths.read_app_info(tmp_path) is None
    (tmp_path / paths.APP_MARKER).write_text(json.dumps({"version": "1.2.3"}), encoding="utf-8")
    assert paths.read_app_info(tmp_path) == {"version": "1.2.3"}
    (tmp_path / paths.APP_MARKER).write_text("not json", encoding="utf-8")
    assert paths.read_app_info(tmp_path) is None


def test_data_dir_checkout_packaged_and_override(monkeypatch, tmp_path):
    monkeypatch.delenv("LEAUDIO_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert paths.data_dir(packaged=False) == paths.REPO_ROOT
    assert paths.data_dir(packaged=True) == tmp_path / "LE Audio for Windows"
    monkeypatch.setenv("LEAUDIO_DATA_DIR", str(tmp_path / "elsewhere"))
    assert paths.data_dir(packaged=True) == tmp_path / "elsewhere"


def test_tests_run_from_a_checkout():
    assert not paths.PACKAGED and paths.APP_DIR == paths.REPO_ROOT


def test_packaged_shortcuts_start_pythonw_with_the_module(monkeypatch, tmp_path):
    program, arguments = autostart.launcher(packaged=True)
    assert program == Path(sys.prefix) / "pythonw.exe" and arguments == "-m leaudio.tray"
    assert autostart.launcher(packaged=False) == (Path(sys.executable).parent / "leaudio-tray.exe", "")
    # The installer owns the packaged app's Start menu entry.
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(paths, "PACKAGED", True)
    assert not autostart.ensure_start_menu() and not autostart.start_menu_path().exists()


def test_uninstall_removes_only_shortcuts_into_the_app(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(autostart, "desktop_dir", lambda: tmp_path / "desktop")
    autostart.enable()
    autostart.set_desktop_shortcut(True)
    target = autostart.shortcut_target(autostart.shortcut_path())
    assert target and Path(target).name == "leaudio-tray.exe"
    assert autostart.remove_shortcuts(tmp_path / "some other app") == []
    assert autostart.is_enabled()
    removed = autostart.remove_shortcuts(Path(sys.executable).parent)
    assert set(removed) == {autostart.shortcut_path(), autostart.desktop_path()}
    assert not autostart.is_enabled() and not autostart.has_desktop_shortcut()


def test_switch_tasks_must_run_this_python():
    python = r"C:\Program Files\LE Audio for Windows\python\pythonw.exe"
    assert card_mode.tasks_run_this_python([python, python.upper()], python)
    assert not card_mode.tasks_run_this_python([python], python)  # one task missing
    assert not card_mode.tasks_run_this_python([python, r"C:\repo\.venv\Scripts\pythonw.exe"], python)
    assert card_mode.tasks_run_this_python([f'"{python}"', python, ""], python)


def test_firmware_ready_needs_every_listed_file(tmp_path):
    assert not fetch_firmware.is_ready(tmp_path)
    manifest = {"files": {"LICENCE.ibt_firmware": {}, "ibt-0040-0041.sfi": {}, "ibt-0040-0041.ddc": {}}}
    (tmp_path / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    for name in list(manifest["files"])[:2]:
        (tmp_path / name).write_bytes(b"x")
    assert not fetch_firmware.is_ready(tmp_path)
    (tmp_path / "ibt-0040-0041.ddc").write_bytes(b"x")
    assert fetch_firmware.is_ready(tmp_path)  # a manifest from before "failed" existed
    (tmp_path / "MANIFEST.json").write_text(json.dumps({**manifest, "failed": 1}), encoding="utf-8")
    assert not fetch_firmware.is_ready(tmp_path)  # some other file than these failed
    (tmp_path / "MANIFEST.json").write_text(json.dumps({**manifest, "failed": 0}), encoding="utf-8")
    assert fetch_firmware.is_ready(tmp_path)


def checks(**changes):
    values = dict(card="le", firmware=True, device="LE Audio", device_found=True,
                  outputs=["LE Audio (VB-Audio Virtual Cable)"], saved=["EAH-AZ100"])
    values.update(changes)
    return setup_window.Checks(**values)


def test_setup_guide_opens_only_while_a_step_is_missing():
    assert not setup_window.needed(checks())
    assert not setup_window.needed(checks(card="windows-ready"))  # Card mode switches back by itself
    for missing in (dict(card="windows"), dict(card="missing"), dict(firmware=False),
                    dict(device_found=False), dict(saved=[])):
        assert setup_window.needed(checks(**missing)), missing


def test_setup_guide_steps():
    done = setup_window.steps(checks())
    assert [s.done for s in done] == [True, True, True, True]
    first_run = setup_window.steps(checks(card="windows", firmware=False, device_found=False, saved=[]))
    assert [s.done for s in first_run] == [False, False, False, False]
    keys = [key for step in first_run for _label, key in step.actions]
    assert {"zadig", "firmware", "vbcable", "use-output", "pair"} <= set(keys)
    assert "8087 and 0033" in first_run[0].text  # the Zadig safety check is spelled out
    assert "Needs steps 1 and 2 first" in first_run[3].text
    ready = setup_window.steps(checks(card="windows-ready"))[0]
    assert ready.actions == [("Switch to LE Audio", "switch-le")]


def test_uninstall_clean_up(monkeypatch, tmp_path):
    calls = []
    data = tmp_path / "data"
    (data / "state").mkdir(parents=True)
    monkeypatch.setattr(uninstall, "user_data_dir", lambda: data)
    monkeypatch.setattr(tray, "request_quit", lambda: calls.append("quit") or True)
    monkeypatch.setattr(card_mode, "current_mode", lambda: "le")
    monkeypatch.setattr(card_mode, "install_mode", lambda mode: calls.append(mode) or {"driver": "Intel"})
    monkeypatch.setattr(card_mode, "remove_tasks", lambda: calls.append("tasks"))
    monkeypatch.setattr(autostart, "remove_shortcuts", lambda app_dir: calls.append("shortcuts") or [])
    questions = []

    def ask(text, default_no):
        questions.append(text)
        return "Bluetooth card" in text  # yes to the card, no to deleting the data

    done = uninstall.run(silent=False, ask=ask)
    assert calls == ["quit", "windows", "tasks", "shortcuts"]
    assert len(questions) == 2 and data.is_dir()
    assert any("switched to Windows Bluetooth" in line for line in done)

    calls.clear()
    uninstall.run(silent=False, ask=lambda text, default_no: True)
    assert not data.exists()
    calls.clear()
    monkeypatch.setattr(card_mode, "install_mode", lambda mode: (_ for _ in ()).throw(OSError("no admin")))
    done = uninstall.run(silent=True, ask=lambda *_: (_ for _ in ()).throw(AssertionError("asked")))
    assert "card: failed (see the log)" in done and "tasks" in calls  # goes on after a failed step


def test_quit_request(monkeypatch):
    # Own names: never signal the user's real tray while the tests run.
    monkeypatch.setattr(tray, "MUTEX_NAME", "Local\\leaudio-test-tray-mutex")
    monkeypatch.setattr(tray, "QUIT_EVENT_NAME", "Local\\leaudio-test-tray-quit")
    assert not tray.is_running()
    assert tray.request_quit(timeout=1.0)  # nothing to quit

    mutex = tray.single_instance()
    event = tray.quit_event()
    quit_called = []

    def fake_tray():
        tray.wait_for_quit_request(event, lambda: quit_called.append(True))
        import ctypes
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(mutex))  # the process "exits"

    import threading
    worker = threading.Thread(target=fake_tray, daemon=True)
    worker.start()
    assert tray.is_running()
    assert tray.request_quit(timeout=5.0)
    worker.join(5)
    assert quit_called == [True] and not tray.is_running()


def test_set_device_changes_what_the_service_captures(tmp_path):
    svc = service.Service(service.Config(device="LE Audio"), tmp_path)
    svc._do_device("Realtek Digital Output")
    assert svc.config.device == svc.switch.name == "Realtek Digital Output"
    assert service.Config.load(tmp_path).device == "Realtek Digital Output"


def test_installer_calls_uninstall_only_functions_only_while_uninstalling():
    """Inno Setup evaluates the Check functions of [Run] and [UninstallRun]
    entries while it installs, where UninstallSilent is not allowed: the
    install failed at "Saving uninstall information" (2026-12-01). Such calls
    belong in [Code] procedures that run during uninstall."""
    script = (paths.REPO_ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
    section = ""
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped.lower()
        elif section != "[code]" and not stripped.startswith(";"):
            assert "UninstallSilent" not in line, f"{section}: {stripped}"
    assert "procedure CurUninstallStepChanged" in script and "-m leaudio.uninstall" in script
