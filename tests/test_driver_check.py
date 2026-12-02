import json

from leaudio import driver_check
from leaudio.driver_check import classify, parse_pnp_json

INTEL = {
    "InstanceId": "USB\\VID_8087&PID_0033\\5&3B72E4CF&0&14",
    "FriendlyName": "Intel(R) Wireless Bluetooth(R)",
    "Class": "Bluetooth",
    "Status": "OK",
    "Present": True,
    "Service": "BTHUSB",
    "InfPath": "oem197.inf",
    "DriverVersion": "24.70.0.4",
}


def test_single_object_and_intel_driver():
    devices = parse_pnp_json(json.dumps(INTEL))
    assert len(devices) == 1
    assert classify(devices) == driver_check.WINDOWS_BT


def test_winusb_present_wins_over_ghost_entry():
    ghost = dict(INTEL, Present=False, InstanceId="USB\\VID_8087&PID_0033\\OLD")
    winusb = dict(INTEL, Service="WinUSB", Class="USBDevice", InfPath="oem250.inf")
    devices = parse_pnp_json(json.dumps([ghost, winusb]))
    assert devices[0].present
    assert classify(devices) == driver_check.WINUSB


def test_missing_and_other():
    assert classify(parse_pnp_json("[]")) == driver_check.MISSING
    assert classify(parse_pnp_json("")) == driver_check.MISSING
    other = dict(INTEL, Service="libusbK")
    assert classify(parse_pnp_json(json.dumps([other]))) == driver_check.OTHER


# The card's USB port after a failed restart into its bootloader (2026-12-02):
# the card is gone, Windows shows a device that does not answer at that port.
GHOST = dict(INTEL, Present=False, Status="Unknown", Service="WinUSB")
FAILED_HERE = r"USB\VID_0000&PID_0002\5&3B72E4CF&0&14"
FAILED_ELSEWHERE = r"USB\VID_0000&PID_0002\5&1111111&0&3"


def test_a_card_that_stopped_answering_is_stuck_not_missing():
    text = json.dumps({"Card": [GHOST], "Failed": [FAILED_HERE]})
    devices, failed = driver_check.parse_state_json(text)
    state = driver_check.CardDriverState(classify(devices, failed), devices)
    assert state.kind == driver_check.STUCK
    message = driver_check.describe(state)
    assert "stopped responding" in message and "Restart Windows" in message
    assert "BIOS" not in message


def test_a_failed_device_on_another_port_is_not_the_card():
    devices, failed = driver_check.parse_state_json(json.dumps({"Card": GHOST, "Failed": FAILED_ELSEWHERE}))
    assert failed == [FAILED_ELSEWHERE]  # a single item arrives as a plain string
    assert classify(devices, failed) == driver_check.MISSING


def test_a_present_card_wins_over_a_failed_device():
    devices, failed = driver_check.parse_state_json(json.dumps({"Card": [INTEL], "Failed": [FAILED_HERE]}))
    assert classify(devices, failed) == driver_check.WINDOWS_BT


def test_state_json_without_failed_devices_and_the_old_format():
    assert driver_check.parse_state_json(json.dumps({"Card": [], "Failed": None})) == ([], [])
    devices, failed = driver_check.parse_state_json(json.dumps([INTEL]))  # plain list, as before
    assert len(devices) == 1 and failed == []
