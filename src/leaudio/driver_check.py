"""Show which Windows driver the Bluetooth card (USB 8087:0033) uses.

Read-only and needs no administrator rights: it asks Windows through
Get-PnpDevice / Get-PnpDeviceProperty. It never opens the card.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys

from leaudio.paths import CARD_PID, CARD_VID

WINUSB = "winusb"  # card is ready for Bumble
WINDOWS_BT = "windows-bluetooth"  # Intel driver, Windows Bluetooth stack owns it
MISSING = "missing"  # no such device present
STUCK = "stuck"  # on the card's USB port: a device that does not answer (Code 43)
# Windows' stand-in for a USB device that did not answer its descriptor request
# ("Unknown USB Device (Device Descriptor Request Failed)").
FAILED_DEVICE_PREFIX = "USB\\VID_0000&PID_0002\\"
OTHER = "other"  # some other driver (e.g. libusbK)
UNKNOWN = "unknown"  # could not ask Windows

_PS_SCRIPT = rf"""
$ErrorActionPreference = 'SilentlyContinue'
$all = @(Get-PnpDevice)
$items = @($all | Where-Object {{ $_.InstanceId -like 'USB\VID_{CARD_VID:04X}&PID_{CARD_PID:04X}*' }} | ForEach-Object {{
  $id = $_.InstanceId
  [pscustomobject]@{{
    InstanceId    = $id
    FriendlyName  = $_.FriendlyName
    Class         = $_.Class
    Status        = "$($_.Status)"
    Present       = [bool]$_.Present
    Service       = (Get-PnpDeviceProperty -InstanceId $id -KeyName 'DEVPKEY_Device_Service').Data
    InfPath       = (Get-PnpDeviceProperty -InstanceId $id -KeyName 'DEVPKEY_Device_DriverInfPath').Data
    DriverVersion = (Get-PnpDeviceProperty -InstanceId $id -KeyName 'DEVPKEY_Device_DriverVersion').Data
  }}
}})
# Devices that did not answer (e.g. the card after a failed restart, 2026-12-02).
$failed = @($all | Where-Object {{ $_.Present -and $_.InstanceId -like 'USB\VID_0000&PID_0002\*' }} | ForEach-Object {{ $_.InstanceId }})
ConvertTo-Json -InputObject @{{ Card = $items; Failed = $failed }} -Depth 4
"""


@dataclasses.dataclass
class PnpDevice:
    instance_id: str
    friendly_name: str | None
    device_class: str | None
    status: str | None
    present: bool
    service: str | None
    inf_path: str | None
    driver_version: str | None


@dataclasses.dataclass
class CardDriverState:
    kind: str
    devices: list[PnpDevice]
    error: str | None = None

    @property
    def device(self) -> PnpDevice | None:
        return self.devices[0] if self.devices else None


def port_of(instance_id: str) -> str:
    """The USB port part of an instance id (its last part, after the device's
    VID/PID): the same for whatever device sits on that port."""
    return instance_id.rsplit("\\", 1)[-1].upper()


def classify(devices: list[PnpDevice], failed: list[str] | tuple[str, ...] = ()) -> str:
    present = [d for d in devices if d.present]
    if not present:
        ports = {port_of(d.instance_id) for d in devices}  # where the card was seen before
        if any(port_of(f) in ports for f in failed if f.upper().startswith(FAILED_DEVICE_PREFIX)):
            return STUCK
        return MISSING
    service = (present[0].service or "").lower()
    if service == "winusb":
        return WINUSB
    if service in ("bthusb", "ibtusb"):  # also card_mode.WINDOWS_SERVICES
        return WINDOWS_BT
    return OTHER


def parse_state_json(text: str) -> tuple[list[PnpDevice], list[str]]:
    """(card entries, ids of present devices that did not answer) from _PS_SCRIPT."""
    text = text.strip()
    data = json.loads(text) if text else {}
    if not (isinstance(data, dict) and "Card" in data):
        return parse_items(data), []
    failed = data.get("Failed") or []
    if isinstance(failed, str):
        failed = [failed]
    return parse_items(data.get("Card")), [str(f) for f in failed]


def parse_pnp_json(text: str) -> list[PnpDevice]:
    text = text.strip()
    return parse_items(json.loads(text)) if text else []


def parse_items(data: object) -> list[PnpDevice]:
    if not data:
        return []
    if isinstance(data, dict):  # a single object when there is one item
        data = [data]
    devices = [
        PnpDevice(
            instance_id=item.get("InstanceId", ""),
            friendly_name=item.get("FriendlyName"),
            device_class=item.get("Class"),
            status=item.get("Status"),
            present=bool(item.get("Present")),
            service=item.get("Service"),
            inf_path=item.get("InfPath"),
            driver_version=item.get("DriverVersion"),
        )
        for item in data
    ]
    # Present devices first, so `.device` is the one that matters.
    devices.sort(key=lambda d: not d.present)
    return devices


def read_state() -> CardDriverState:
    if sys.platform != "win32":
        return CardDriverState(UNKNOWN, [], "not Windows")
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_SCRIPT],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            # The tray app has no console: without this every call flashes a
            # terminal window (seen 2026-11-30).
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        devices, failed = parse_state_json(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        return CardDriverState(UNKNOWN, [], str(error))
    return CardDriverState(classify(devices, failed), devices)


STUCK_MESSAGE = (
    "The Bluetooth card stopped responding (Windows shows it as \"Unknown USB Device "
    "(Device Descriptor Request Failed)\"). Restart Windows to wake it up. If it is still "
    "missing after that, shut down, switch the PC off at the power supply for 30 seconds "
    "and start it again. Nothing on the card is damaged: its firmware is only in memory."
)


def describe(state: CardDriverState) -> str:
    if state.kind == STUCK:
        return STUCK_MESSAGE
    device = state.device
    lines = []
    if device is not None:
        lines.append(f"Device:  {device.friendly_name} ({device.instance_id})")
        lines.append(
            f"Driver:  service={device.service} inf={device.inf_path} "
            f"version={device.driver_version} class={device.device_class} "
            f"status={device.status}"
        )
    if state.kind == WINUSB:
        lines.append("OK: the card uses WinUSB and is ready for Bumble.")
    elif state.kind == WINDOWS_BT:
        lines.append(
            "The card still uses the Intel driver (Windows Bluetooth). "
            "Switch it to WinUSB first: see docs/STAGE1_GUIDE.md."
        )
    elif state.kind == MISSING:
        lines.append(
            f"No present USB device {CARD_VID:04X}:{CARD_PID:04X}. Is Bluetooth "
            "enabled in the BIOS? Try a restart."
        )
    elif state.kind == OTHER:
        lines.append(
            "The card uses an unexpected driver. Bumble needs WinUSB "
            "(not libusbK or libusb-win32): see docs/STAGE1_GUIDE.md."
        )
    else:
        lines.append(f"Could not read the driver state: {state.error}")
    return "\n".join(lines)


def main() -> None:
    state = read_state()
    print(describe(state))
    sys.exit(0 if state.kind == WINUSB else 1)


if __name__ == "__main__":
    main()
