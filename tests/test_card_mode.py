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
