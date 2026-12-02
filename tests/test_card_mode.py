import pytest

from leaudio import card_mode, driver_check


def option(provider, version, inf_class, winusb, name="oem1.inf"):
    return card_mode.DriverOption(
        inf_path=rf"C:\WINDOWS\INF\{name}", provider=provider, description="Intel(R) Wireless Bluetooth(R)",
        version=version, inf_class=inf_class, winusb=winusb, index=0)


# What SetupAPI lists for the card on this PC (2026-11-30), see leaudio-card-mode status.
OPTIONS = [
    option("Intel Corporation", "22.160.0.3", "Bluetooth", False, "oem102.inf"),
    option("Intel Corporation", "22.190.0.2", "Bluetooth", False, "oem158.inf"),
    option("Intel Corporation", "24.70.0.4", "Bluetooth", False, "oem197.inf"),
    option("libwdi", "6.1.7600.16385", "USBDevice", True, "oem175.inf"),
]


def test_picks_newest_intel_for_windows_and_winusb_for_le():
    assert card_mode.pick_option("windows", OPTIONS).inf_name == "oem197.inf"
    assert card_mode.pick_option("le", OPTIONS).inf_name == "oem175.inf"


def test_refuses_anything_else():
    others = [option("Realtek", "1.0.0.0", "Bluetooth", False),
              option("libwdi", "6.1.7600.16385", "USBDevice", False),  # not WinUSB (libusbK)
              option("Intel Corporation", "24.70.0.4", "Net", False)]
    for mode in ("windows", "le"):
        with pytest.raises(card_mode.ModeError):
            card_mode.pick_option(mode, others)
    with pytest.raises(card_mode.ModeError):
        card_mode.pick_option("other", OPTIONS)


def test_reads_inf_class_and_winusb_in_both_encodings(tmp_path):
    text = "[Version]\r\nSignature=\"$Windows NT$\"\r\nClass = USBDevice ; comment\r\n" \
           "[Install.Services]\r\nInclude=winusb.inf\r\n"
    utf16 = tmp_path / "a.inf"
    utf16.write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))
    ansi = tmp_path / "b.inf"
    ansi.write_bytes(text.replace("USBDevice", "Bluetooth").replace("winusb", "bthusb").encode("latin-1"))
    assert card_mode.read_inf_version_section(str(utf16)) == ("USBDevice", True)
    assert card_mode.read_inf_version_section(str(ansi)) == ("Bluetooth", False)
    assert card_mode.read_inf_version_section(str(tmp_path / "missing.inf")) == (None, False)


def test_mode_from_driver_state():
    def state(kind):
        return driver_check.CardDriverState(kind, [])

    assert card_mode.current_mode(state(driver_check.WINUSB)) == "le"
    assert card_mode.current_mode(state(driver_check.WINDOWS_BT)) == "windows"
    assert card_mode.current_mode(state(driver_check.MISSING)) is None


def test_request_does_nothing_when_already_there(monkeypatch):
    monkeypatch.setattr(card_mode, "current_mode", lambda state=None: "le")
    monkeypatch.setattr(card_mode, "restart_pending", lambda: False)
    monkeypatch.setattr(card_mode, "run_elevated", lambda args: pytest.fail("no admin prompt"))
    assert card_mode.request("le").startswith("Already")


def test_version_text():
    assert card_mode._version_text((24 << 48) | (70 << 32) | (0 << 16) | 4) == "24.70.0.4"


@pytest.mark.skipif(not card_mode.sys.platform.startswith("win"), reason="SetupAPI")
def test_setupapi_finds_the_card_and_its_two_kinds_of_driver():
    try:
        found = card_mode.describe_options()
    except card_mode.ModeError as error:
        pytest.skip(f"no card here: {error}")
    options = [card_mode.DriverOption(**o) for o in found["options"]]
    assert found["instance_id"].upper().startswith(card_mode.CARD_PREFIX)
    assert card_mode.pick_option("windows", options).provider.startswith("Intel")
    if not any(o.provider.lower() == "libwdi" for o in options):
        pytest.skip("Zadig has not run on this PC: no WinUSB package yet")
    assert card_mode.pick_option("le", options).winusb


def test_mode_from_the_driver_service(monkeypatch):
    for service, mode in (("WinUSB", "le"), ("BTHUSB", "windows"), ("libusbK", None), ("", None), (None, None)):
        monkeypatch.setattr(card_mode, "card_service", lambda service=service: service)
        assert card_mode.current_mode() == mode, service


def test_falls_back_to_powershell_when_setupapi_fails(monkeypatch):
    def broken():
        raise OSError("no setupapi")

    monkeypatch.setattr(card_mode, "card_service", broken)
    monkeypatch.setattr(card_mode.driver_check, "read_state",
                        lambda: driver_check.CardDriverState(driver_check.WINUSB, []))
    assert card_mode.current_mode() == "le"


class FakeCard:
    """The card as card_mode._CardDevice sees it, without SetupAPI."""

    def __init__(self, log, disable=card_mode.CR_SUCCESS, install_error=None,
                 enable=card_mode.CR_SUCCESS, starts_after=1):
        self.log, self._disable, self._install_error, self._enable = log, disable, install_error, enable
        self.starts_after, self.polls = starts_after, 0
        self.instance_id = r"USB\VID_8087&PID_0033\5&0&0&1"
        self.options = OPTIONS

    def disable(self):
        self.log.append("disable")
        return self._disable

    def install(self, chosen):
        self.log.append(f"install {chosen.inf_name}")
        if self._install_error:
            raise card_mode.ModeError(self._install_error)
        return True  # DiInstallDevice may ask for a reboot; a started device does not need one

    def enable(self):
        self.log.append("enable")
        return self._enable

    def started(self):
        self.polls += 1
        return self.polls >= self.starts_after, "flags 0x180600a"

    def restart(self):
        self.log.append("restart")
        return True, "restarted"

    def close(self):
        self.log.append("close")


@pytest.fixture
def keep(monkeypatch):
    log = []
    target = {"mode": "windows"}

    def use(mode="windows", **card):
        target["mode"] = mode
        monkeypatch.setattr(card_mode, "_CardDevice", lambda: FakeCard(log, **card))
        return log

    monkeypatch.setattr(card_mode.time, "sleep", lambda s: None)
    monkeypatch.setattr(card_mode, "current_mode", lambda state=None: target["mode"])
    return use


@pytest.mark.parametrize("mode, package", [("windows", "oem197.inf"), ("le", "oem175.inf")])
def test_both_ways_keep_the_device_entries(keep, mode, package):
    log = keep(mode, starts_after=3)
    result = card_mode._switch_keeping_entries(mode)
    assert log == ["disable", f"install {package}", "enable", "close"]
    assert result["mode"] == mode and result["reboot_needed"] is False
    assert "kept the device entries" in result["details"]


@pytest.mark.parametrize("mode", ["windows", "le"])
def test_a_card_in_use_is_left_alone(keep, monkeypatch, mode):
    log = keep(mode, disable=card_mode.CR_REMOVE_VETOED)
    monkeypatch.setattr(card_mode, "is_admin", lambda: True)
    monkeypatch.setattr(card_mode, "_windows_fresh", lambda: pytest.fail("no fallback: nothing may change"))
    with pytest.raises(card_mode.SwitchBlocked, match="Nothing was changed"):
        card_mode.install_mode(mode)
    assert log == ["disable", "close"]


def test_another_disable_error_changes_nothing(keep):
    log = keep(disable=0x5)  # CR_INVALID_DEVNODE
    assert card_mode._switch_keeping_entries("windows") is None
    assert log == ["disable", "close"]


def test_a_failed_install_enables_the_card_again(keep):
    log = keep(install_error="DiInstallDevice failed (Windows error 5)")
    assert card_mode._switch_keeping_entries("windows") is None
    assert log == ["disable", "install oem197.inf", "enable", "close"]


def test_a_card_that_does_not_start_is_left_to_the_fallback(keep, monkeypatch):
    keep(starts_after=10**9)
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(card_mode.time, "monotonic", lambda: next(clock))
    assert card_mode._switch_keeping_entries("windows") is None


def test_windows_falls_back_to_uninstalling(monkeypatch):
    calls = []
    monkeypatch.setattr(card_mode, "is_admin", lambda: True)
    monkeypatch.setattr(card_mode, "_switch_keeping_entries", lambda mode: calls.append("keep"))
    monkeypatch.setattr(card_mode, "_windows_fresh", lambda: calls.append("fresh") or {"mode": "windows"})
    assert card_mode.install_mode("windows") == {"mode": "windows"}
    assert calls == ["keep", "fresh"]


def test_le_falls_back_to_installing_on_the_running_card(keep, monkeypatch):
    log = keep("le")
    monkeypatch.setattr(card_mode, "is_admin", lambda: True)
    monkeypatch.setattr(card_mode, "_switch_keeping_entries", lambda mode: None)
    result = card_mode.install_mode("le")
    assert log == ["install oem175.inf", "restart", "close"]
    assert result["mode"] == "le" and result["reboot_needed"] is False


def test_a_half_done_switch_runs_again(monkeypatch, tmp_path):
    pending = {"value": True}
    calls = []
    monkeypatch.setattr(card_mode, "current_mode", lambda state=None: "le")  # WinUSB set, Intel still runs
    monkeypatch.setattr(card_mode, "restart_pending", lambda: pending["value"])
    monkeypatch.setattr(card_mode, "is_admin", lambda: False)
    monkeypatch.setattr(card_mode, "tasks_allowed", lambda: (False, "a developer checkout"))
    monkeypatch.setattr(card_mode.acl, "current_user_sid", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.setattr(card_mode.time, "sleep", lambda s: None)
    monkeypatch.setattr(card_mode, "RESULT_PATH", tmp_path / "card-mode.json")
    monkeypatch.setattr(card_mode, "RELOAD_FIRMWARE_FLAG", tmp_path / "reload-firmware")

    def elevated(args):
        calls.append(args[:2])
        pending["value"] = False

    monkeypatch.setattr(card_mode, "run_elevated", elevated)
    assert card_mode.request("le") == f"Switched to {card_mode.MODES['le']}."
    assert calls == [["switch", "le"]]


async def test_the_tray_says_how_to_finish_a_half_done_switch(monkeypatch):
    from leaudio import link

    async def refused(name):
        raise link.usb1.USBErrorAccess()

    monkeypatch.setattr(link, "open_transport", refused)
    monkeypatch.setattr(card_mode, "restart_pending", lambda: True)
    with pytest.raises(link.SetupError, match="Card mode > LE Audio again, or restart Windows"):
        await link._open_card_transport(link.LinkOptions(), retry=False)


def test_switching_to_le_audio_no_longer_asks_for_a_firmware_restart(monkeypatch, tmp_path):
    """Restarting the card into its bootloader after Windows Bluetooth mode
    once left it off the USB bus (2026-12-02); the card keeps Intel's firmware."""
    modes = iter(["windows", "le"])
    monkeypatch.setattr(card_mode, "current_mode", lambda state=None: next(modes))
    monkeypatch.setattr(card_mode, "restart_pending", lambda: False)
    monkeypatch.setattr(card_mode, "is_admin", lambda: False)
    monkeypatch.setattr(card_mode, "tasks_allowed", lambda: (False, "a developer checkout"))
    monkeypatch.setattr(card_mode.acl, "current_user_sid", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.setattr(card_mode, "run_elevated", lambda args: None)
    monkeypatch.setattr(card_mode.time, "sleep", lambda s: None)
    monkeypatch.setattr(card_mode, "RESULT_PATH", tmp_path / "card-mode.json")
    flag = tmp_path / "reload-firmware"
    monkeypatch.setattr(card_mode, "RELOAD_FIRMWARE_FLAG", flag)
    assert card_mode.request("le").startswith("Switched")
    assert not flag.exists()
