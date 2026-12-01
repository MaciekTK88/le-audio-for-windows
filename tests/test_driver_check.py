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
