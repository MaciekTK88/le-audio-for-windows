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
OTHER = "other"  # some other driver (e.g. libusbK)
UNKNOWN = "unknown"  # could not ask Windows

_PS_SCRIPT = rf"""
$ErrorActionPreference = 'SilentlyContinue'
$items = @(Get-PnpDevice | Where-Object {{ $_.InstanceId -like 'USB\VID_{CARD_VID:04X}&PID_{CARD_PID:04X}*' }} | ForEach-Object {{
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
ConvertTo-Json -InputObject $items -Depth 3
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


def classify(devices: list[PnpDevice]) -> str:
    present = [d for d in devices if d.present]
    if not present:
        return MISSING
    service = (present[0].service or "").lower()
    if service == "winusb":
        return WINUSB
    if service in ("bthusb", "ibtusb"):  # also card_mode.WINDOWS_SERVICES
        return WINDOWS_BT
    return OTHER


def parse_pnp_json(text: str) -> list[PnpDevice]:
    text = text.strip()
    if not text:
        return []
    data = json.loads(text)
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
        devices = parse_pnp_json(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        return CardDriverState(UNKNOWN, [], str(error))
    return CardDriverState(classify(devices), devices)


def describe(state: CardDriverState) -> str:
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
