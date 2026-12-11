"""Which card the app uses: the known list, exactly one present, never guess.

The AX211 is the tested card; the AX210 and BE200 are experimental. These
tests drive the real selection code (card_mode's SetupAPI walk,
driver_check's PnP parsing, the setup guide, link.card) with fake Windows
answers, so they run without a card.
"""

import json

import pytest

from leaudio import card_mode, cards, driver_check, link, setup_window

AX211_ID = r"USB\VID_8087&PID_0033\5&1A2B3C4D&0&14"
AX210_ID = r"USB\VID_8087&PID_0032\6&1A2B3C4D&0&3"
BE200_ID = r"USB\VID_8087&PID_0036\7&5E6F7A8B&0&9"
# Present on many PCs, never to be touched:
KEYBOARD_ID = r"USB\VID_046D&PID_C52B\5&1&0&2"  # a Logitech receiver
AX201_ID = r"USB\VID_8087&PID_0026\5&2&0&10"  # an Intel card Bumble's driver does not know
INTERFACE_ID = r"USB\VID_8087&PID_0033&MI_00\6&0&0&0000"  # an interface, not the card itself
HUB_ID = r"USB\ROOT_HUB30\4&1&0&0"

EACH_CARD = [(AX211_ID, cards.AX211), (AX210_ID, cards.AX210), (BE200_ID, cards.BE200)]


# --- the list ---------------------------------------------------------------------

def test_the_known_list_is_bumbles():
    from bumble.drivers import intel

    assert {(cards.INTEL_VID, m.pid) for m in cards.KNOWN} == intel.INTEL_USB_PRODUCTS
    assert [m for m in cards.KNOWN if m.tested] == [cards.AX211]
    assert cards.DEFAULT is cards.AX211


@pytest.mark.parametrize("model, transport, prefix", [
    (cards.AX211, "usb:8087:0033", "USB\\VID_8087&PID_0033\\"),
    (cards.AX210, "usb:8087:0032", "USB\\VID_8087&PID_0032\\"),
    (cards.BE200, "usb:8087:0036", "USB\\VID_8087&PID_0036\\"),
])
def test_transport_and_setupapi_prefix_use_the_cards_pid(model, transport, prefix):
    assert model.transport == transport
    assert model.instance_prefix == prefix
    assert ("untested" in model.label) is not model.tested


@pytest.mark.parametrize("instance_id, model", EACH_CARD)
def test_one_present_card_of_each_kind(instance_id, model):
    ids = [HUB_ID, KEYBOARD_ID, instance_id, AX201_ID, INTERFACE_ID]
    assert cards.one_card(ids) == (instance_id, model)
    assert cards.one_card([instance_id.lower()])[1] is model  # Windows ids are case-insensitive


def test_no_card():
    with pytest.raises(cards.NoCard, match="no supported Intel Bluetooth card"):
        cards.one_card([])
    with pytest.raises(cards.NoCard):
        cards.one_card([HUB_ID, KEYBOARD_ID])


@pytest.mark.parametrize("pair", [(AX211_ID, BE200_ID), (AX210_ID, AX210_ID.replace("6&1A", "6&FF"))])
def test_two_cards_are_refused(pair):
    with pytest.raises(cards.SeveralCards, match="exactly one"):
        cards.one_card([*pair, KEYBOARD_ID])


@pytest.mark.parametrize("unknown", [AX201_ID, INTERFACE_ID, KEYBOARD_ID,
                                     r"USB\VID_8087&PID_00330\1", r"USB\VID_8088&PID_0033\1"])
def test_an_unknown_pid_is_never_a_card(unknown):
    assert cards.model_for_instance_id(unknown) is None
    with pytest.raises(cards.NoCard):
        cards.one_card([unknown])


# --- the driver switch (SetupAPI) ---------------------------------------------------

class FakeSetupApi:
    """SetupAPI as card_mode calls it, listing `devices` [(instance id, service)]."""

    def __init__(self, devices):
        self.devices = devices
        self.lists_open = 0

    def SetupDiGetClassDevsW(self, *args):  # noqa: N802 - Windows name
        self.lists_open += 1
        return 1

    def SetupDiEnumDeviceInfo(self, handle, index, data):  # noqa: N802
        if index >= len(self.devices):
            return False
        data._obj.DevInst = 100 + index
        return True

    def SetupDiGetDeviceInstanceIdW(self, handle, data, buffer, size, required):  # noqa: N802
        buffer.value = self.devices[data._obj.DevInst - 100][0]
        return True

    def SetupDiGetDeviceRegistryPropertyW(self, handle, data, prop, kind, buffer, size, required):  # noqa: N802
        buffer.value = self.devices[data._obj.DevInst - 100][1]
        return True

    def SetupDiDestroyDeviceInfoList(self, handle):  # noqa: N802
        self.lists_open -= 1
        return True

    def SetupDiDestroyDriverInfoList(self, *args):  # noqa: N802
        return True


class FakeCfgmgr:
    """cfgmgr32: records every call that would change a device."""

    def __init__(self, pending=()):
        self.pending = set(pending)  # DevInst values with DN_NEED_RESTART
        self.changes = []

    def CM_Get_DevNode_Status(self, flags, problem, devinst, _):  # noqa: N802
        flags._obj.value = card_mode.DN_STARTED | (card_mode.DN_NEED_RESTART if devinst in self.pending else 0)
        return card_mode.CR_SUCCESS

    def CM_Disable_DevNode(self, devinst, flags):  # noqa: N802
        self.changes.append(("disable", devinst))
        return card_mode.CR_SUCCESS

    def CM_Enable_DevNode(self, devinst, flags):  # noqa: N802
        self.changes.append(("enable", devinst))
        return card_mode.CR_SUCCESS


@pytest.fixture
def windows(monkeypatch):
    """Fake the PC's USB devices for card_mode; returns the fakes."""
    state = {}

    def use(devices, pending=()):
        state["api"] = FakeSetupApi(devices)
        state["cfgmgr"] = FakeCfgmgr(pending)
        monkeypatch.setattr(card_mode, "_setupapi", lambda: state["api"])
        monkeypatch.setattr(card_mode, "_cfgmgr", lambda: state["cfgmgr"])
        monkeypatch.setattr(card_mode._CardDevice, "_read_drivers", lambda self: None)
        return state["api"], state["cfgmgr"]

    return use


@pytest.mark.parametrize("instance_id, model", EACH_CARD)
def test_setupapi_finds_one_card_of_each_kind(windows, instance_id, model):
    api, _ = windows([(HUB_ID, "USBHUB3"), (KEYBOARD_ID, "HidUsb"), (instance_id, "WinUSB"),
                      (INTERFACE_ID, "WinUSB"), (AX201_ID, "BTHUSB")])
    assert card_mode.present_card() == card_mode.PresentCard(model, instance_id, "WinUSB")
    assert card_mode.card_service() == "WinUSB"
    assert card_mode.current_mode() == "le"
    card = card_mode._CardDevice()
    assert (card.instance_id, card.model, card.data.DevInst) == (instance_id, model, 102)
    card.close()
    assert api.lists_open == 0


def test_setupapi_with_no_card(windows):
    api, _ = windows([(HUB_ID, "USBHUB3"), (KEYBOARD_ID, "HidUsb")])
    assert card_mode.present_card() is None
    assert card_mode.card_service() is None
    with pytest.raises(card_mode.ModeError, match="no supported Intel Bluetooth card"):
        card_mode._CardDevice()
    assert not card_mode.restart_pending()
    assert api.lists_open == 0


def test_setupapi_with_two_cards_refuses_everything(windows):
    api, cfgmgr = windows([(AX211_ID, "WinUSB"), (KEYBOARD_ID, "HidUsb"), (BE200_ID, "BTHUSB")], pending={100})
    with pytest.raises(card_mode.SeveralCards, match="exactly one"):
        card_mode.present_card()
    with pytest.raises(card_mode.SeveralCards):
        card_mode._CardDevice()
    assert card_mode.current_mode() is None  # unknown, so the tray tries link.card, which explains
    assert not card_mode.restart_pending()
    assert not card_mode.winusb_package_available()
    assert api.lists_open == 0
    assert cfgmgr.changes == []


@pytest.mark.parametrize("devices", [[(AX211_ID, "WinUSB"), (BE200_ID, "WinUSB")],
                                     [(AX201_ID, "BTHUSB"), (KEYBOARD_ID, "HidUsb")],
                                     []])
@pytest.mark.parametrize("mode", ["le", "windows"])
def test_the_switch_touches_nothing_unless_exactly_one_card(windows, monkeypatch, devices, mode):
    _, cfgmgr = windows(devices)
    monkeypatch.setattr(card_mode, "is_admin", lambda: True)
    monkeypatch.setattr(card_mode, "scan_for_hardware", lambda: pytest.fail("no scan"))
    with pytest.raises(card_mode.ModeError):
        card_mode.install_mode(mode)
    assert cfgmgr.changes == []


@pytest.mark.parametrize("instance_id, model", EACH_CARD)
def test_the_switch_disables_only_the_card(windows, monkeypatch, instance_id, model):
    _, cfgmgr = windows([(KEYBOARD_ID, "HidUsb"), (instance_id, "BTHUSB"), (AX201_ID, "BTHUSB")])
    winusb = card_mode.DriverOption(inf_path=r"C:\WINDOWS\INF\oem175.inf", provider="libwdi",
                                    description=model.name, version="6.1.7600.16385", inf_class="USBDevice",
                                    winusb=True, index=0)
    installed = []
    monkeypatch.setattr(card_mode._CardDevice, "_read_drivers", lambda self: self.options.append(winusb))
    monkeypatch.setattr(card_mode._CardDevice, "install",
                        lambda self, option: installed.append((self.instance_id, option.inf_name)) or False)
    monkeypatch.setattr(card_mode._CardDevice, "started", lambda self: (True, "started"))
    monkeypatch.setattr(card_mode, "current_mode", lambda state=None: "le")
    monkeypatch.setattr(card_mode.time, "sleep", lambda s: None)
    result = card_mode._switch_keeping_entries("le")
    assert installed == [(instance_id, "oem175.inf")]
    assert cfgmgr.changes == [("disable", 101), ("enable", 101)]
    assert result["mode"] == "le"


def test_restart_pending_only_for_the_one_card(windows):
    windows([(KEYBOARD_ID, "HidUsb"), (BE200_ID, "WinUSB")], pending={101})
    assert card_mode.restart_pending()
    windows([(KEYBOARD_ID, "HidUsb"), (BE200_ID, "WinUSB")], pending={100})  # the keyboard
    assert not card_mode.restart_pending()


# --- Windows' answer through PowerShell (driver_check) ----------------------------

def pnp(instance_id, present=True, service="WinUSB"):
    return {"InstanceId": instance_id, "FriendlyName": "Intel(R) Wireless Bluetooth(R)",
            "Class": "USBDevice", "Status": "OK", "Present": present, "Service": service,
            "InfPath": "oem175.inf", "DriverVersion": "6.1.7600.16385"}


def test_powershell_asks_only_for_the_known_cards():
    for model in cards.KNOWN:
        assert f"$_.InstanceId -like '{model.instance_prefix}*'" in driver_check._PS_SCRIPT
    # Plus the one read-only look for a device that did not answer (a stuck card).
    assert f"-like '{driver_check.FAILED_DEVICE_PREFIX}*'" in driver_check._PS_SCRIPT
    assert driver_check._PS_SCRIPT.count("-like") == len(cards.KNOWN) + 1


@pytest.mark.parametrize("instance_id, model", EACH_CARD)
def test_pnp_state_names_the_present_card(instance_id, model):
    ghost = pnp(AX211_ID.replace("5&1A", "5&00"), present=False)
    state = driver_check.CardDriverState(
        driver_check.WINUSB, driver_check.parse_pnp_json(json.dumps([ghost, pnp(instance_id)])))
    assert driver_check.classify(state.devices) == driver_check.WINUSB
    assert state.card is model
    assert driver_check.card_transport(state) == model.transport
    assert model.label in driver_check.describe(state)


def test_pnp_with_two_cards_or_none():
    devices = driver_check.parse_pnp_json(json.dumps([pnp(AX211_ID), pnp(AX210_ID, service="BTHUSB")]))
    assert driver_check.classify(devices) == driver_check.SEVERAL
    state = driver_check.CardDriverState(driver_check.SEVERAL, devices)
    assert state.card is None
    assert "exactly one" in driver_check.describe(state)
    for unknown in ([], [pnp(AX201_ID)], [pnp(AX211_ID, present=False)]):
        assert driver_check.classify(driver_check.parse_pnp_json(json.dumps(unknown))) == driver_check.MISSING


def test_unknown_state_opens_the_ax211_as_before():
    state = driver_check.CardDriverState(driver_check.UNKNOWN, [], "PowerShell failed")
    assert driver_check.card_transport(state) == "usb:8087:0033"


# --- link.card opens the present card -----------------------------------------------

def open_refused(monkeypatch):
    """link.card up to opening the card, which is refused; returns the names it tried."""
    opened = []

    async def refused(name):
        opened.append(name)
        raise link.usb1.USBErrorAccess()

    monkeypatch.setattr(link, "use_project_firmware_dir", lambda: None)
    monkeypatch.setattr(link.fetch_firmware, "is_ready", lambda folder: True)
    monkeypatch.setattr(link, "open_transport", refused)
    monkeypatch.setattr(card_mode, "restart_pending", lambda: False)
    return opened


@pytest.mark.parametrize("instance_id, model", EACH_CARD)
async def test_link_opens_the_present_cards_transport(monkeypatch, instance_id, model):
    """The usual case needs SetupAPI only: no PowerShell (about 2 s per card start)."""
    opened = open_refused(monkeypatch)
    monkeypatch.setattr(card_mode, "present_card", lambda: card_mode.PresentCard(model, instance_id, "WinUSB"))
    monkeypatch.setattr(link.driver_check, "read_state", lambda: pytest.fail("PowerShell is not needed"))
    with pytest.raises(link.SetupError, match=model.transport):
        async with link.card(link.LinkOptions()):
            pass
    assert opened == [model.transport]


@pytest.mark.parametrize("instance_id, model", EACH_CARD)
async def test_link_asks_powershell_when_setupapi_cannot_say(monkeypatch, instance_id, model):
    def no_setupapi():
        raise OSError("no setupapi")

    opened = open_refused(monkeypatch)
    state = driver_check.CardDriverState(driver_check.WINUSB,
                                         driver_check.parse_pnp_json(json.dumps([pnp(instance_id)])))
    monkeypatch.setattr(card_mode, "present_card", no_setupapi)
    monkeypatch.setattr(link.driver_check, "read_state", lambda: state)
    with pytest.raises(link.SetupError, match=model.transport):
        async with link.card(link.LinkOptions()):
            pass
    assert opened == [model.transport]


async def test_link_explains_a_card_that_is_not_on_winusb(monkeypatch):
    open_refused(monkeypatch)
    monkeypatch.setattr(card_mode, "present_card",
                        lambda: card_mode.PresentCard(cards.AX211, AX211_ID, "BTHUSB"))
    state = driver_check.CardDriverState(driver_check.WINDOWS_BT,
                                         driver_check.parse_pnp_json(json.dumps([pnp(AX211_ID)])))
    monkeypatch.setattr(link.driver_check, "read_state", lambda: state)
    monkeypatch.setattr(link, "open_transport", lambda name: pytest.fail("nothing may be opened"))
    with pytest.raises(link.SetupError, match="Intel driver"):
        async with link.card(link.LinkOptions()):
            pass


async def test_link_refuses_two_cards(monkeypatch):
    def several():
        raise card_mode.SeveralCards("2 supported Intel Bluetooth cards present")

    devices = driver_check.parse_pnp_json(json.dumps([pnp(AX211_ID), pnp(BE200_ID)]))
    monkeypatch.setattr(link, "use_project_firmware_dir", lambda: None)
    monkeypatch.setattr(card_mode, "present_card", several)
    monkeypatch.setattr(link.driver_check, "read_state",
                        lambda: driver_check.CardDriverState(driver_check.classify(devices), devices))
    monkeypatch.setattr(link, "open_transport", lambda name: pytest.fail("nothing may be opened"))
    with pytest.raises(link.SetupError, match="exactly one"):
        async with link.card(link.LinkOptions()):
            pass


# --- the setup guide --------------------------------------------------------------

def checks(**changes):
    values = dict(card="windows", firmware=True, device="LE Audio", device_found=True,
                  outputs=["LE Audio (VB-Audio Virtual Cable)"], saved=["EAH-AZ100"])
    values.update(changes)
    return setup_window.Checks(**values)


@pytest.mark.parametrize("instance_id, model", EACH_CARD)
def test_setup_guide_names_this_pcs_usb_id_in_zadig(monkeypatch, instance_id, model):
    monkeypatch.setattr(card_mode, "present_card", lambda: card_mode.PresentCard(model, instance_id, "BTHUSB"))
    monkeypatch.setattr(card_mode, "winusb_package_available", lambda: False)
    card, found = setup_window.read_card()
    assert (card, found) == ("windows", model)
    text = setup_window.steps(checks(card=card, card_model=found))[0].text
    assert f"8087 and {model.pid:04X} (third box empty)" in text
    assert ("experimental" in text) is not model.tested
    ready = setup_window.steps(checks(card="le", card_model=found))[0].text
    assert ready.startswith(f"The {model.name} is on the WinUSB driver")
    assert ("experimental" in ready) is not model.tested


def test_setup_guide_with_two_cards_or_none(monkeypatch):
    def several():
        raise card_mode.SeveralCards("2 supported Intel Bluetooth cards present")

    monkeypatch.setattr(card_mode, "present_card", several)
    assert setup_window.read_card() == ("several", None)
    assert setup_window.needed(checks(card="several"))
    assert "exactly one" in setup_window.steps(checks(card="several"))[0].text
    monkeypatch.setattr(card_mode, "present_card", lambda: None)
    assert setup_window.read_card() == ("missing", None)
    missing = setup_window.steps(checks(card="missing"))[0].text
    for model in cards.KNOWN:
        assert model.usb_id in missing
