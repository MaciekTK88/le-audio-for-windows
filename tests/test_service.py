import asyncio
import types

from bumble import core

from leaudio import audio_output, autostart, headphones, link, service, tray


def test_config_round_trip(tmp_path):
    config = service.Config.load(tmp_path)  # no file yet: defaults
    assert config.device == "LE Audio" and config.auto_switch and config.audio_mode == "low_latency"
    config.auto_switch = False
    config.saved_defaults = {"0": "speakers"}
    config.save(tmp_path)
    again = service.Config.load(tmp_path)
    assert again.auto_switch is False and again.saved_defaults == {"0": "speakers"}
    (tmp_path / service.CONFIG_NAME).write_text("{broken", encoding="utf-8")
    assert service.Config.load(tmp_path).auto_switch is True


class FakeOutputs:
    def __init__(self, monkeypatch, defaults):
        self.defaults = dict(defaults)
        self.az100 = {"id": "az", "name": "AZ100 (VB-Audio Virtual Cable)"}
        monkeypatch.setattr(audio_output, "find_output", lambda name: self.az100)
        monkeypatch.setattr(audio_output, "default_outputs", lambda: dict(self.defaults))
        monkeypatch.setattr(audio_output, "set_default", self.set_default)

    def set_default(self, device_id, roles=audio_output.ROLES):
        for role in roles:
            self.defaults[role] = device_id


def test_output_switch_and_restore(monkeypatch):
    outputs = FakeOutputs(monkeypatch, {0: "spdif", 1: "spdif", 2: "headset"})
    switch = audio_output.OutputSwitch("AZ100")
    assert "AZ100" in switch.switch_to_output()
    assert outputs.defaults == {0: "az", 1: "az", 2: "az"}
    assert switch.saved == {"0": "spdif", "1": "spdif", "2": "headset"}
    switch.restore()
    assert outputs.defaults == {0: "spdif", 1: "spdif", 2: "headset"} and switch.saved == {}


def test_restore_keeps_a_device_the_user_picked_meanwhile(monkeypatch):
    outputs = FakeOutputs(monkeypatch, {0: "spdif", 1: "spdif", 2: "headset"})
    switch = audio_output.OutputSwitch("AZ100")
    switch.switch_to_output()
    outputs.defaults[1] = "hdmi"  # the user chose another output while streaming
    switch.restore()
    assert outputs.defaults == {0: "spdif", 1: "hdmi", 2: "headset"}


def test_switching_twice_keeps_the_first_saved_defaults(monkeypatch):
    outputs = FakeOutputs(monkeypatch, {0: "spdif", 1: "spdif", 2: "spdif"})
    switch = audio_output.OutputSwitch("AZ100", saved={"0": "spdif"})
    outputs.defaults = {0: "az", 1: "az", 2: "az"}  # left switched by a crash
    switch.switch_to_output()
    assert switch.saved == {"0": "spdif"}


def test_icon_images_for_every_state():
    for state in tray.COLORS:
        image = tray.icon_image(state)
        assert image.size == (64, 64) and image.getpixel((32, 32))[3] == 255


def test_autostart_shortcut(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert not autostart.is_enabled()
    autostart.enable()
    assert autostart.is_enabled() and autostart.shortcut_path().stat().st_size > 0
    autostart.disable()
    assert not autostart.is_enabled()


async def test_waits_for_both_then_streams_with_the_one_that_came(monkeypatch):
    monkeypatch.setattr(service, "SECOND_EARBUD_S", 0.05)
    attempts = []

    class FakeConnection:
        EVENT_DISCONNECTION = "disconnection"

        def __init__(self, handle):
            self.handle = handle

        def on(self, event, handler):  # the service notes why a link ends
            pass

        def remove_listener(self, event, handler):
            pass

    device = types.SimpleNamespace(connections={})

    async def connect_member(_device, member, timeout, interrupt=None):
        attempts.append(member)
        await asyncio.sleep(0.01)
        if member == "left" and len(attempts) >= 3:  # out of the case on the 2nd round
            device.connections[1] = FakeConnection(1)
            return device.connections[1]
        raise core.TimeoutError()

    monkeypatch.setattr(link, "connect_member", connect_member)
    svc = service.Service(service.Config())
    svc._stop = asyncio.Event()
    connections = await asyncio.wait_for(svc._wait_for_earbuds(device, [headphones.Headphones("Buds", ["left", "right"])]), 5)
    assert [c.handle for c in connections] == [1]
    assert svc.status.state == "connecting"
    assert attempts[:4] == ["left", "right", "left", "right"]


async def run_once_then_stop(svc, monkeypatch, mode):
    from leaudio import card_mode as cm

    monkeypatch.setattr(cm, "current_mode", lambda state=None: mode)

    async def no_card():
        raise AssertionError("must not touch the card")

    monkeypatch.setattr(svc, "_run_card", no_card)
    monkeypatch.setattr(service.audio_output, "com_thread", lambda: None)
    statuses = []
    svc.on_status = lambda status: (statuses.append(status.state), svc.request_stop())
    await asyncio.wait_for(svc.run(), 5)
    return statuses


async def test_windows_mode_leaves_the_card_alone(monkeypatch):
    statuses = await run_once_then_stop(service.Service(service.Config()), monkeypatch, "windows")
    assert statuses[0] == "windows" and statuses[-1] == "stopped"


async def test_bluetooth_off_leaves_the_card_alone(monkeypatch, tmp_path):
    svc = service.Service(service.Config(bluetooth_on=False), state_dir=tmp_path)
    statuses = await run_once_then_stop(svc, monkeypatch, "le")
    assert statuses[0] == "off"


async def test_mode_request_switches_and_turns_bluetooth_on(monkeypatch, tmp_path):
    from leaudio import card_mode as cm

    calls = []
    monkeypatch.setattr(cm, "request", lambda mode: calls.append(mode) or "Switched")
    svc = service.Service(service.Config(bluetooth_on=False), state_dir=tmp_path)
    svc._loop = asyncio.get_running_loop()
    svc._stop = asyncio.Event()
    svc._wake = asyncio.Event()
    svc.mode = "windows"
    svc._do_mode("le")
    assert svc._pending_mode == "le" and not svc._active()
    await svc._switch_mode("le")
    assert calls == ["le"] and svc._pending_mode is None and svc.config.bluetooth_on


def test_sound_effects_detection():
    realtek_on = {  # FxProperties of Realtek Digital Output, 2026-11-30, enhancements on
        "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},13": ["{DDD6EC70-B6A2-460b-BEB2-BB8138FE9CE9}"],
        "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},14": ["{ACE4B6FC-0E07-4f56-A9FF-1526DD35AB3B}"],
        "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},0": "{00000000-0000-0000-0000-000000000000}",
    }
    assert audio_output.effects_on(realtek_on)
    realtek_off = dict(realtek_on, **{"{1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E},5": 1})
    assert not audio_output.effects_on(realtek_off)
    assert not audio_output.effects_on({"{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},13":
                                        ["{00000000-0000-0000-0000-000000000000}"]})
    assert not audio_output.effects_on({})


def test_audio_modes_map_to_valid_link_settings(tmp_path):
    from leaudio import link

    for name, mode in service.AUDIO_MODES.items():
        svc = service.Service(service.Config(audio_mode=name), state_dir=tmp_path)
        options = svc._options()
        assert options.setting is link.SETTINGS[mode.setting]
        assert svc.audio_mode.depth in (1, 2) and svc.audio_mode.buffer_ms >= 15
    low = service.Service(service.Config(), state_dir=tmp_path)._options()
    assert (low.retransmission_number, low.max_transport_latency_ms) == (2, 8)
    unknown = service.Service(service.Config(audio_mode="nonsense"), state_dir=tmp_path)
    assert unknown.audio_mode is service.AUDIO_MODES["low_latency"]


async def test_changing_the_audio_mode_restarts_the_stream(tmp_path):
    svc = service.Service(service.Config(), state_dir=tmp_path)
    svc._session_stop = asyncio.Event()
    svc._do_audio_mode("stable")
    assert svc.config.audio_mode == "stable" and svc._session_stop.is_set()
    assert service.Config.load(tmp_path).audio_mode == "stable"


def test_the_log_says_why_a_stream_ended():
    """Every end that was not Quit used to be logged as "earbud left"."""
    assert service.end_reason(True, True, True) == "quit"
    assert service.end_reason(False, True, True) == "earbud left"
    assert service.end_reason(False, False, True).startswith("a request from the tray")
    assert service.end_reason(False, False, False) == "error or end of the stream"


def test_saved_headphones_menu_builds_with_pystray():
    import pystray

    forgotten = []
    saved = [headphones.Headphones("EAH-AZ100", ["a", "b"]), headphones.Headphones("Headset", ["c"])]
    items = tray.saved_headphones_items(pystray, saved, forgotten.append)
    assert [i.text for i in items] == ["EAH-AZ100 (2 earbuds)", "Headset"]
    forget = list(items[1].submenu.items)[0]
    forget(None)  # what pystray does on a click
    assert forgotten == [saved[1]]
    assert [i.text for i in tray.saved_headphones_items(pystray, [], forgotten.append)] == ["(none yet)"]


def test_the_whole_tray_menu_builds(monkeypatch, tmp_path):
    """main() up to the event loop: every menu item's text, state and
    submenu is evaluated (a bad action crashed the tray on 2026-12-01)."""
    import pystray

    from leaudio import earbuds_info

    seen = []

    def walk(menu):
        for item in menu.items:
            if item is pystray.Menu.SEPARATOR:
                continue
            seen.append(item.text)
            _ = (item.visible, item.checked, item.default, item.enabled)
            if item.submenu:
                walk(item.submenu)

    monkeypatch.setattr(pystray.Icon, "run", lambda self, setup=None: walk(self.menu))
    monkeypatch.setattr(tray, "single_instance", lambda: object())
    monkeypatch.setattr(tray, "setup_logging", lambda: None)
    monkeypatch.setattr(earbuds_info, "STATE_DIR", tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))  # main() moves old Startup shortcuts
    headphones.save(tmp_path, [headphones.Headphones("Buds", ["a", "b"])])
    tray.main()
    assert {"Pair new headphones...", "Buds (2 earbuds)", "Forget", "Quit"} <= set(seen)


def test_autostart_moves_a_shortcut_from_before_the_rename(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert not autostart.migrate()  # nothing to move
    autostart.startup_dir().mkdir(parents=True)
    old = autostart.startup_dir() / autostart.OLD_SHORTCUT_NAMES[0]
    old.write_bytes(b"old shortcut")
    assert autostart.migrate()
    assert not old.exists() and autostart.is_enabled()


def test_start_menu_and_desktop_shortcuts_with_the_app_icon(monkeypatch, tmp_path):
    import subprocess

    from leaudio import appicon

    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(autostart, "desktop_dir", lambda: tmp_path / "desktop")
    assert autostart.ensure_start_menu() and autostart.start_menu_path().is_file()
    assert not autostart.ensure_start_menu()  # already there
    autostart.set_desktop_shortcut(True)
    assert autostart.has_desktop_shortcut()
    icon = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"(New-Object -ComObject WScript.Shell).CreateShortcut('{autostart.desktop_path()}').IconLocation"],
        capture_output=True, text=True, check=True).stdout.strip()
    assert icon.lower() == f"{appicon.ICON_PATH},0".lower()
    autostart.set_desktop_shortcut(False)
    assert not autostart.has_desktop_shortcut()


def test_app_icon_has_every_size(tmp_path):
    from PIL import Image

    from leaudio import appicon

    path = appicon.ensure_icon(tmp_path / "app.ico")
    assert set(Image.open(path).info["sizes"]) == {(s, s) for s in appicon.ICO_SIZES}


def test_the_output_is_found_by_its_name_not_by_a_part_of_another():
    match = audio_output.name_matches
    assert match("LE Audio", "LE Audio (VB-Audio Virtual Cable)")
    assert match("Realtek Digital Output", "Realtek Digital Output (Realtek USB Audio)")
    assert match("realtek digital output (realtek usb audio)", "Realtek Digital Output (Realtek USB Audio)")
    assert not match("LE Audio", "Speakers (Apple Audio Device)")  # contains "le audio"
    assert not match("LE Audio", "LE Audio 2 (VB-Audio Virtual Cable)")
    assert not match("", "Speakers (Realtek(R) Audio)")


def test_a_capture_that_finds_no_device_lets_go_of_portaudio(monkeypatch):
    import sys

    import pytest

    from leaudio import capture

    class FakePyAudio:
        terminated = False

        def get_loopback_device_info_generator(self):
            return iter([{"name": "Speakers (Apple Audio Device) [Loopback]", "index": 3}])

        def terminate(self):
            FakePyAudio.terminated = True

    monkeypatch.setitem(sys.modules, "pyaudiowpatch", types.SimpleNamespace(PyAudio=FakePyAudio))
    with pytest.raises(RuntimeError, match="No loopback device matches 'LE Audio'"):
        capture.LoopbackCapture("LE Audio", 48000)
    assert FakePyAudio.terminated


def test_card_mode_and_driver_check_agree_on_windows_drivers(monkeypatch):
    from leaudio import card_mode, driver_check

    for service_name in ("BTHUSB", "ibtusb"):
        monkeypatch.setattr(card_mode, "card_service", lambda s=service_name: s)
        assert card_mode.current_mode() == "windows"
        device = driver_check.PnpDevice(r"USB\VID_8087&PID_0033\5&0&0&1", None, None, None, True, service_name,
                                        None, None)
        assert driver_check.classify([device]) == driver_check.WINDOWS_BT


def test_a_long_status_fits_in_a_notification():
    """Windows holds 255 characters; pystray raised ValueError for the stuck-card message."""
    from leaudio import driver_check

    assert tray.notification_text("Streaming") == "Streaming"
    text = tray.notification_text(driver_check.STUCK_MESSAGE)
    assert len(driver_check.STUCK_MESSAGE) > tray.NOTIFICATION_MAX >= len(text)
    assert text.endswith("…") and driver_check.STUCK_MESSAGE.startswith(text[:-1])


def test_the_tray_log_hides_most_of_each_bluetooth_address():
    import logging

    assert tray.mask_addresses("connected AA:BB:CC:DD:EE:0F/P and aa-bb-cc-dd-ee-01") == \
        "connected XX:XX:XX:XX:EE:0F/P and XX-XX-XX-XX-ee-01"
    text = r"USB\VID_8087&PID_0033 at 12:30:45.123"
    assert tray.mask_addresses(text) == text  # not an address
    formatter = tray._MaskingFormatter("%(message)s")
    try:
        raise ConnectionError("could not connect to AA:BB:CC:DD:EE:02")
    except ConnectionError:
        import sys

        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "pairing %s failed",
                                   ("AA:BB:CC:DD:EE:01/P",), sys.exc_info())
    text = formatter.format(record)
    assert "AA:BB" not in text and "XX:XX:XX:XX:EE:01/P" in text and "XX:XX:XX:XX:EE:02" in text


def test_left_click_shows_the_status_and_never_turns_bluetooth_off(monkeypatch, tmp_path):
    """2026-12-02: the left click turned our Bluetooth off in LE Audio mode, and
    one click right after a card switch stopped the stream. Now it shows the
    status; only the menu's Bluetooth item turns it on or off."""
    import pystray

    from leaudio import earbuds_info

    events = []
    services = []

    class RecordingService(service.Service):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            services.append(self)

        def set_bluetooth(self, on):
            events.append(("bluetooth", on))

    def run(icon, setup=None):
        icon.menu(icon)  # left click in LE Audio mode
        services[0].mode = "windows"
        icon.menu(icon)  # left click in Windows Bluetooth mode
        services[0].mode = "le"
        next(item for item in icon.menu.items if item.text == "Bluetooth")(icon)  # the menu item

    monkeypatch.setattr(tray, "Service", RecordingService)
    monkeypatch.setattr(pystray.Icon, "run", run)
    monkeypatch.setattr(pystray.Icon, "notify", lambda icon, message, title=None: events.append(("notify", title)))
    monkeypatch.setattr(pystray.Icon, "remove_notification", lambda icon: None)
    monkeypatch.setattr(tray.os, "startfile", lambda target: events.append(("open", target)))
    monkeypatch.setattr(tray, "single_instance", lambda: object())
    monkeypatch.setattr(tray, "setup_logging", lambda: None)
    monkeypatch.setattr(earbuds_info, "STATE_DIR", tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    tray.main()
    assert events == [("notify", "LE Audio for Windows"), ("open", "ms-settings:bluetooth"), ("bluetooth", False)]


def test_bluetooth_on_off_is_logged(tmp_path, caplog):
    svc = service.Service(service.Config(bluetooth_on=True), state_dir=tmp_path)
    with caplog.at_level("INFO", logger="leaudio.service"):
        svc._do_bluetooth(False)
        svc._do_bluetooth(False)  # no change: no second line
    assert [r.getMessage() for r in caplog.records if "Bluetooth turned" in r.getMessage()] == [
        "Bluetooth turned off from the tray menu"]
