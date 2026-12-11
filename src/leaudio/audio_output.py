"""Windows default output: make the headphones' playback device the default
while they stream, and give the previous default back afterwards.

That device is e.g. a VB-Cable "CABLE Input" renamed in Windows' Sound
settings (docs/USAGE.md). Apps play to it, we capture it with WASAPI
loopback, like any other output. Switching uses Windows' IPolicyConfig (the
interface the Sound settings use; via pycaw), which needs no admin rights.
COM must be initialised in the calling thread (`com_thread()`).
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

ROLES = (0, 1, 2)  # eConsole, eMultimedia, eCommunications


def com_thread() -> None:
    """Initialise COM for this thread (once per thread, before any call here)."""
    import comtypes

    comtypes.CoInitialize()


def name_matches(wanted: str, friendly: str) -> bool:
    """Whether the Windows endpoint name `friendly` ("LE Audio (VB-Audio
    Virtual Cable)") is the device the user calls `wanted`: the whole name,
    or the device's own part before the adapter in brackets. Not any name
    that merely contains it: "Speakers (Apple Audio Device)" contains
    "le audio", and the app made such a device the default and captured it."""
    wanted, friendly = wanted.strip().lower(), friendly.strip().lower()
    return bool(wanted) and (friendly == wanted or friendly.startswith(wanted + " ("))


def find_output(name: str) -> dict[str, str] | None:
    """The active playback endpoint called `name` (name_matches)."""
    from pycaw.constants import DEVICE_STATE, EDataFlow
    from pycaw.pycaw import AudioUtilities

    for device in AudioUtilities.GetAllDevices(
        data_flow=EDataFlow.eRender.value, device_state=DEVICE_STATE.ACTIVE.value
    ):
        if device.FriendlyName and name_matches(name, device.FriendlyName):
            return {"id": device.id, "name": device.FriendlyName}
    return None


def output_names() -> list[str]:
    """Names of the active playback devices (for picking one in the setup guide)."""
    from pycaw.constants import DEVICE_STATE, EDataFlow
    from pycaw.pycaw import AudioUtilities

    devices = AudioUtilities.GetAllDevices(
        data_flow=EDataFlow.eRender.value, device_state=DEVICE_STATE.ACTIVE.value
    )
    return sorted({device.FriendlyName for device in devices if device.FriendlyName})


def default_outputs() -> dict[int, str]:
    """Endpoint id of the default output per role (console, multimedia, communications)."""
    from pycaw.pycaw import AudioUtilities

    enumerator = AudioUtilities.GetDeviceEnumerator()
    result = {}
    for role in ROLES:
        try:
            result[role] = enumerator.GetDefaultAudioEndpoint(0, role).GetId()
        except Exception:  # noqa: BLE001 - no default for this role
            pass
    return result


AUDIBLE = 1e-4  # peak level (-80 dBFS) from which an output counts as playing


def playing(device_id: str | None = None) -> bool:
    """Whether sound plays right now on the default output or on `device_id`
    (Windows' level meter, about 1 ms per output). An app that only holds an
    output open and renders silence does not count.

    QueryInterface, not ctypes.cast: a cast comtypes pointer takes no COM
    reference of its own but still releases one when it is freed, so the
    meter was released twice; the garbage collector's later Release then
    crashed the tray (access violation, 2026-12-10)."""
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

    enumerator = AudioUtilities.GetDeviceEnumerator()
    endpoints = [lambda: enumerator.GetDefaultAudioEndpoint(0, 1)]
    if device_id is not None:
        endpoints.append(lambda: enumerator.GetDevice(device_id))
    for endpoint in endpoints:
        try:
            interface = endpoint().Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None)
            if interface.QueryInterface(IAudioMeterInformation).GetPeakValue() >= AUDIBLE:
                return True
        except Exception as error:  # noqa: BLE001 - no default output, or it just went away
            logger.debug("no level from an output: %r", error)
    return False


def set_default(device_id: str, roles: tuple[int, ...] = ROLES) -> None:
    import comtypes
    from pycaw.api.policyconfig import IPolicyConfig
    from pycaw.constants import CLSID_CPolicyConfigClient

    policy = comtypes.CoCreateInstance(CLSID_CPolicyConfigClient, IPolicyConfig, comtypes.CLSCTX_ALL)
    for role in roles:
        policy.SetDefaultEndpoint(device_id, role)  # raises COMError on failure


class OutputSwitch:
    """Switch the default output to the headphones' playback device and back.

    `saved` (the previous defaults) is kept by the caller across restarts, so
    a crash or shutdown while switched can be undone at the next start.
    """

    def __init__(self, name: str, saved: dict[str, str] | None = None) -> None:
        self.name = name
        self.saved: dict[str, str] = dict(saved or {})

    def switch_to_output(self) -> str:
        target = find_output(self.name)
        if target is None:
            return f"no playback device named {self.name!r}"
        current = default_outputs()
        if all(device == target["id"] for device in current.values()):
            return f"{target['name']} is already the default"
        # Remember what to give back, unless we switched before and never back.
        self.saved = {str(role): device for role, device in current.items()
                      if device != target["id"]} or self.saved
        set_default(target["id"])
        return f"default output: {target['name']}"

    def restore(self) -> str:
        if not self.saved:
            return "nothing to restore"
        target = find_output(self.name)
        current = default_outputs()
        restored = []
        for role_text, device in self.saved.items():
            role = int(role_text)
            # Only where our device is still the default: the user may have
            # picked something else meanwhile.
            if target is not None and current.get(role) != target["id"]:
                continue
            try:
                set_default(device, (role,))
                restored.append(role)
            except Exception as error:  # noqa: BLE001 - that device may be gone
                logger.warning("could not restore the default output for role %d: %r", role, error)
        self.saved = {}
        return f"restored the previous default output (roles {restored})" if restored else "kept the current default output"

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "saved": self.saved}


# Windows' per-output effect settings (registry, readable without admin).
# Audio enhancements on = effect plug-ins (APOs) listed and Disable_SysFx not 1.
# 2026-11-30: Realtek's effects on "Realtek Digital Output" added a room
# reverb that WASAPI loopback recorded (a click came back with a tail of
# -32 dB at 200 ms); with enhancements off the capture was digitally dry.
FX_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render\{}\FxProperties"
DISABLE_SYSFX = "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5"
APO_LISTS = (
    "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},5", "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},6",
    "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},7", "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},13",
    "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},14", "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},15",
    "{d3993a3f-99c2-4402-b5ec-a92a0367664b},5", "{d3993a3f-99c2-4402-b5ec-a92a0367664b},6",
    "{d3993a3f-99c2-4402-b5ec-a92a0367664b},7",
)
NO_APO = "{00000000-0000-0000-0000-000000000000}"


def effects_on(values: dict[str, Any]) -> bool:
    """From an output's FxProperties values: are its effect plug-ins active?"""
    lowered = {name.lower(): value for name, value in values.items()}
    if lowered.get(DISABLE_SYSFX) == 1:
        return False
    for name in APO_LISTS:
        value = lowered.get(name)
        items = value if isinstance(value, (list, tuple)) else [value] if value else []
        if any(str(item).strip().upper() not in ("", NO_APO) for item in items):
            return True
    return False


def output_effects_on(device_id: str) -> bool | None:
    """Whether Windows applies sound effects (enhancements) to this output,
    or None if it cannot be read. `device_id` as in find_output()."""
    import winreg

    guid = device_id.rsplit(".", 1)[-1]
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, FX_KEY.format(guid)) as key:
            values = {}
            index = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                values[name] = value
                index += 1
    except OSError:
        return None
    return effects_on(values)


def effects_warning(name: str) -> str | None:
    """A one-line warning if `name` has Windows sound effects switched on."""
    try:
        output = find_output(name)
    except Exception:  # noqa: BLE001 - informative only
        return None
    if output is None or not output_effects_on(output["id"]):
        return None
    return (f"Windows sound effects are on for {output['name']} and get recorded (e.g. reverb): "
            "Settings > System > Sound > the device > Audio enhancements: Off")
