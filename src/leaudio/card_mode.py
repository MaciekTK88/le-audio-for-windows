"""Switch the Bluetooth card between our LE Audio stack and Windows Bluetooth.

    leaudio-card-mode status        which mode the card is in, and the drivers
    leaudio-card-mode le            WinUSB: leaudio-tray / Bumble own the card (LE Audio)
    leaudio-card-mode windows       Intel driver: Windows Bluetooth (other headphones, mouse, phone, ...)
    leaudio-card-mode setup         one-time admin setup for switching without prompts
    leaudio-card-mode remove-setup  undo the setup

A switch installs one of the driver packages Windows already has for the
card (`pnputil /enum-devices ... /drivers` lists them) on that one device:
the libwdi WinUSB package Zadig made, or Intel's newest Bluetooth package.
This is Device Manager's "Let me pick from a list" (SetupAPI
DiInstallDevice), limited to the one present card from `cards.KNOWN` (USB
8087:0033 AX211; experimental: 8087:0032 AX210, 8087:0036 BE200): the code
refuses when none or several of them are present, never touches any other
device, and refuses any package that is not one of those two kinds. Nothing is
written to the card. Both ways the card is disabled first and enabled
after the install (`_switch_keeping_entries`): the paired devices keep
their device entries, and if Windows refuses to stop its Bluetooth (a
device in use) nothing changes. If a later step fails, the older ways run:
towards Windows, uninstall the card's device entry and let Windows detect
it again (`_windows_fresh`); else install on the running card.

Installing a driver needs admin rights, so each switch asks for them (UAC).
Only the installed app, in a folder that only administrators can change
(`acl.install_protected`, normally Program Files), registers two scheduled
tasks at its first switch (per account, `task_names`) that run the switch
elevated without a prompt.
Anyone can start those tasks, so whatever they run must be out of the
user's reach: a developer checkout (code and .venv in the user's folders)
never gets them, and its elevated switch removes tasks an older version
registered for it. The elevated side writes its log and result only to
`paths.ADMIN_DIR`, next to the code it runs.
"""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import json
import logging
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from leaudio import acl, cards, driver_check, earbuds_info
from leaudio.paths import ADMIN_DIR, APP_DIR, PACKAGED, write_text_atomic

logger = logging.getLogger(__name__)

MODES = {
    "le": "LE Audio headphones (this app)",
    "windows": "Windows Bluetooth (other Bluetooth devices)",
}
# Driver services of Windows' own Bluetooth on the card (as driver_check.classify).
WINDOWS_SERVICES = frozenset({"bthusb", "ibtusb"})
TASK_PATH = "\\LE Audio for Windows\\"
OLD_TASK_PATHS = ("\\AZ100\\",)  # before the rename (2026-12-01); they ran az100.card_mode
# Each account's tasks carry its SID (task_names); these bare names are
# from before 2026-12-06, when a second account's setup took them over.
TASK_NAMES = {"le": "Card mode LE Audio", "windows": "Card mode Windows Bluetooth"}
RESULT_PATH = ADMIN_DIR / "card-mode.json"
LOG_PATH = ADMIN_DIR / "card-mode.log"
# Written before 2026-12-02 ahead of LE Audio mode, to restart the card into
# its bootloader (which once left it off the USB bus). Now link.card() only
# deletes a leftover one.
RELOAD_FIRMWARE_FLAG = earbuds_info.STATE_DIR / "reload-firmware"


class ModeError(Exception):
    pass


class SwitchBlocked(ModeError):
    """Windows refused to stop the card (someone uses it); nothing was changed."""


class SeveralCards(ModeError):
    """More than one known card is present: nothing is switched or opened."""


BLOCKED_MESSAGES = {
    "le": "Windows is still using a Bluetooth device on the card, for example headphones playing "
          "audio. Stop the playback or disconnect that device in Windows' Bluetooth settings, then "
          "switch again. Nothing was changed.",
    "windows": "Another program is using the card, for example one of this app's command-line "
               "tools. Close it, then switch again. Nothing was changed.",
}


def current_mode(state: driver_check.CardDriverState | None = None) -> str | None:
    """"le" (WinUSB), "windows" (Intel/BTHUSB) or None (absent or other driver)."""
    if state is None:
        try:
            service = card_service()
        except SeveralCards:
            return None
        except (OSError, ModeError):
            state = driver_check.read_state()  # slower: PowerShell
        else:
            kind = (service or "").lower()
            return "le" if kind == "winusb" else "windows" if kind in WINDOWS_SERVICES else None
    return {driver_check.WINUSB: "le", driver_check.WINDOWS_BT: "windows"}.get(state.kind)


# --- SetupAPI ---------------------------------------------------------------

LINE_LEN = 256
MAX_PATH = 260
SPDIT_COMPATDRIVER = 2
SPDRP_SERVICE = 0x4
DIGCF_PRESENT = 0x2
DIGCF_ALLCLASSES = 0x4
ERROR_NO_MORE_ITEMS = 259
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
# cfgmgr32
CR_SUCCESS = 0
CR_REMOVE_VETOED = 0x17
CM_DISABLE_UI_NOT_OK = 0x4  # no veto dialog; without CM_DISABLE_PERSIST it ends at a reboot
DN_STARTED = 0x8
DN_NEED_RESTART = 0x100  # a new driver is set but the old one still runs (Windows wants a reboot)
DN_HAS_PROBLEM = 0x400


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", wintypes.BYTE * 8)]


class SP_DEVINFO_DATA(ctypes.Structure):  # noqa: N801 - Windows name
    _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID),
                ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_size_t)]


class SP_DRVINFO_DATA_W(ctypes.Structure):  # noqa: N801 - Windows name (V2)
    _fields_ = [("cbSize", wintypes.DWORD), ("DriverType", wintypes.DWORD),
                ("Reserved", ctypes.c_size_t),
                ("Description", wintypes.WCHAR * LINE_LEN),
                ("MfgName", wintypes.WCHAR * LINE_LEN),
                ("ProviderName", wintypes.WCHAR * LINE_LEN),
                ("DriverDate", wintypes.FILETIME), ("DriverVersion", ctypes.c_ulonglong)]


class SP_DRVINFO_DETAIL_DATA_W(ctypes.Structure):  # noqa: N801 - Windows name
    _fields_ = [("cbSize", wintypes.DWORD), ("InfDate", wintypes.FILETIME),
                ("CompatIDsOffset", wintypes.DWORD), ("CompatIDsLength", wintypes.DWORD),
                ("Reserved", ctypes.c_size_t),
                ("SectionName", wintypes.WCHAR * LINE_LEN),
                ("InfFileName", wintypes.WCHAR * MAX_PATH),
                ("DrvDescription", wintypes.WCHAR * LINE_LEN),
                ("HardwareID", wintypes.WCHAR * 1)]


def _setupapi() -> Any:
    api = ctypes.WinDLL("setupapi", use_last_error=True)
    api.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    api.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
    api.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(SP_DEVINFO_DATA)]
    api.SetupDiGetDeviceInstanceIdW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.LPWSTR, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD)]
    api.SetupDiBuildDriverInfoList.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.DWORD]
    api.SetupDiEnumDriverInfoW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(SP_DRVINFO_DATA_W)]
    api.SetupDiGetDriverInfoDetailW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), ctypes.POINTER(SP_DRVINFO_DATA_W),
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetupDiDestroyDriverInfoList.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.DWORD]
    api.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    api.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    return api


def _cfgmgr() -> Any:
    cfgmgr = ctypes.WinDLL("cfgmgr32", use_last_error=True)
    cfgmgr.CM_Disable_DevNode.argtypes = [wintypes.DWORD, wintypes.ULONG]
    cfgmgr.CM_Disable_DevNode.restype = wintypes.DWORD
    cfgmgr.CM_Enable_DevNode.argtypes = [wintypes.DWORD, wintypes.ULONG]
    cfgmgr.CM_Enable_DevNode.restype = wintypes.DWORD
    cfgmgr.CM_Get_DevNode_Status.argtypes = [
        ctypes.POINTER(wintypes.ULONG), ctypes.POINTER(wintypes.ULONG), wintypes.DWORD, wintypes.ULONG]
    cfgmgr.CM_Get_DevNode_Status.restype = wintypes.DWORD
    return cfgmgr


def _present_cards(api: Any, handle: Any) -> list[tuple[str, SP_DEVINFO_DATA]]:
    """(instance id, devinfo) of every present device in `handle` that is one
    of the known cards (cards.KNOWN). Every other device is left out here."""
    matches = []
    index = 0
    while True:
        data = SP_DEVINFO_DATA()
        data.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
        if not api.SetupDiEnumDeviceInfo(handle, index, ctypes.byref(data)):
            return matches
        index += 1
        buffer = ctypes.create_unicode_buffer(512)
        if api.SetupDiGetDeviceInstanceIdW(handle, ctypes.byref(data), buffer, 512, None):
            if cards.model_for_instance_id(buffer.value) is not None:
                matches.append((buffer.value, data))


def _the_card(matches: list[tuple[str, SP_DEVINFO_DATA]]) -> tuple[str, cards.CardModel, SP_DEVINFO_DATA]:
    """The one known card among `matches`; ModeError if there is none,
    SeveralCards if there is more than one."""
    try:
        instance_id, model = cards.one_card(instance_id for instance_id, _ in matches)
    except cards.SeveralCards as error:
        raise SeveralCards(str(error)) from error
    except cards.NoCard as error:
        raise ModeError(str(error)) from error
    data = next(data for found, data in matches if found == instance_id)
    return instance_id, model, data


def _present_devices(api: Any) -> Any:
    handle = api.SetupDiGetClassDevsW(None, "USB", None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if handle in (None, INVALID_HANDLE_VALUE):
        raise ModeError(f"SetupDiGetClassDevs failed ({ctypes.get_last_error()})")
    return handle


@dataclasses.dataclass(frozen=True)
class PresentCard:
    model: cards.CardModel
    instance_id: str
    service: str  # driver service ("WinUSB", "BTHUSB", ...), "" if it has none


def present_card() -> PresentCard | None:
    """The present card and its driver service, or None if no known card is
    present. SeveralCards if more than one is. SetupAPI, no admin, no
    process: cheap enough for the tray to poll."""
    api = _setupapi()
    handle = _present_devices(api)
    try:
        matches = _present_cards(api, handle)
        if not matches:
            return None
        instance_id, model, data = _the_card(matches)
        buffer = ctypes.create_unicode_buffer(256)
        if not api.SetupDiGetDeviceRegistryPropertyW(handle, ctypes.byref(data), SPDRP_SERVICE, None,
                                                     buffer, ctypes.sizeof(buffer), None):
            return PresentCard(model, instance_id, "")  # present, no driver service (e.g. being removed)
        return PresentCard(model, instance_id, buffer.value)
    finally:
        api.SetupDiDestroyDeviceInfoList(handle)


def card_service() -> str | None:
    """The driver service of the present card ("WinUSB", "BTHUSB", ...), or
    None if it is not present (present_card)."""
    card = present_card()
    return None if card is None else card.service


def restart_pending() -> bool:
    """Whether a driver switch on the present card is half done: the new
    driver is set, but Windows could not stop the old one (DN_NEED_RESTART).
    `current_mode` then already names the new mode. No admin rights."""
    try:
        api = _setupapi()
        handle = api.SetupDiGetClassDevsW(None, "USB", None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
        if handle in (None, INVALID_HANDLE_VALUE):
            return False
        try:
            matches = _present_cards(api, handle)
            if len(matches) != 1:
                return False
            flags, problem = wintypes.ULONG(0), wintypes.ULONG(0)
            status = _cfgmgr().CM_Get_DevNode_Status(ctypes.byref(flags), ctypes.byref(problem),
                                                     matches[0][1].DevInst, 0)
            return status == CR_SUCCESS and bool(flags.value & DN_NEED_RESTART)
        finally:
            api.SetupDiDestroyDeviceInfoList(handle)
    except OSError:
        return False


@dataclasses.dataclass
class DriverOption:
    inf_path: str
    provider: str
    description: str
    version: str
    inf_class: str | None
    winusb: bool
    index: int  # position in the device's compatible driver list

    @property
    def inf_name(self) -> str:
        return Path(self.inf_path).name.lower()


def _version_text(value: int) -> str:
    return ".".join(str((value >> shift) & 0xFFFF) for shift in (48, 32, 16, 0))


def read_inf_version_section(path: str) -> tuple[str | None, bool]:
    """(Class= from [Version], whether the INF installs the WinUSB service)."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None, False
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("latin-1")
    inf_class = None
    section = ""
    for line in text.splitlines():
        line = line.split(";", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
        elif section == "version" and line.lower().startswith("class") and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            if key.lower() == "class":
                inf_class = value.strip('"')
    return inf_class, "winusb" in text.lower()


class _CardDevice:
    """The one present known card (cards.KNOWN) and its compatible driver
    list. ModeError if none or several of them are present."""

    def __init__(self) -> None:
        self.api = _setupapi()
        self.handle = _present_devices(self.api)
        self.data = SP_DEVINFO_DATA()
        self.instance_id = ""
        self.model: cards.CardModel | None = None
        self.options: list[DriverOption] = []
        self._drivers: list[SP_DRVINFO_DATA_W] = []
        try:
            self.instance_id, self.model, self.data = _the_card(_present_cards(self.api, self.handle))
        except ModeError:
            self.close()
            raise
        self._read_drivers()

    def _read_drivers(self) -> None:
        api = self.api
        if not api.SetupDiBuildDriverInfoList(self.handle, ctypes.byref(self.data), SPDIT_COMPATDRIVER):
            raise ModeError(f"SetupDiBuildDriverInfoList failed ({ctypes.get_last_error()})")
        index = 0
        while True:
            info = SP_DRVINFO_DATA_W()
            info.cbSize = ctypes.sizeof(SP_DRVINFO_DATA_W)
            if not api.SetupDiEnumDriverInfoW(self.handle, ctypes.byref(self.data), SPDIT_COMPATDRIVER,
                                              index, ctypes.byref(info)):
                break
            detail_buffer = ctypes.create_string_buffer(16384)
            detail = ctypes.cast(detail_buffer, ctypes.POINTER(SP_DRVINFO_DETAIL_DATA_W))
            detail.contents.cbSize = ctypes.sizeof(SP_DRVINFO_DETAIL_DATA_W)
            required = wintypes.DWORD()
            api.SetupDiGetDriverInfoDetailW(self.handle, ctypes.byref(self.data), ctypes.byref(info),
                                            detail_buffer, len(detail_buffer), ctypes.byref(required))
            inf_path = detail.contents.InfFileName
            inf_class, winusb = read_inf_version_section(inf_path)
            self._drivers.append(info)
            self.options.append(DriverOption(
                inf_path=inf_path, provider=info.ProviderName, description=info.Description,
                version=_version_text(info.DriverVersion), inf_class=inf_class, winusb=winusb,
                index=index,
            ))
            index += 1

    def install(self, option: DriverOption) -> bool:
        """Install `option` on the card (admin). Returns whether Windows wants a reboot."""
        newdev = ctypes.WinDLL("newdev", use_last_error=True)
        newdev.DiInstallDevice.argtypes = [
            wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
            ctypes.POINTER(SP_DRVINFO_DATA_W), wintypes.DWORD, ctypes.POINTER(wintypes.BOOL)]
        newdev.DiInstallDevice.restype = wintypes.BOOL
        need_reboot = wintypes.BOOL(False)
        info = self._drivers[option.index]
        if not newdev.DiInstallDevice(None, self.handle, ctypes.byref(self.data), ctypes.byref(info), 0,
                                      ctypes.byref(need_reboot)):
            raise ModeError(f"DiInstallDevice failed (Windows error {ctypes.get_last_error()})")
        return bool(need_reboot.value)

    def disable(self) -> int:
        """Device Manager's "Disable device" until the next reboot (admin).
        Returns the CONFIGRET (CR_SUCCESS, or e.g. CR_REMOVE_VETOED)."""
        return int(_cfgmgr().CM_Disable_DevNode(self.data.DevInst, CM_DISABLE_UI_NOT_OK))

    def enable(self) -> int:
        return int(_cfgmgr().CM_Enable_DevNode(self.data.DevInst, 0))

    def started(self) -> tuple[bool, str]:
        """(running without a problem, details) from the device node."""
        flags, problem = wintypes.ULONG(0), wintypes.ULONG(0)
        status = _cfgmgr().CM_Get_DevNode_Status(ctypes.byref(flags), ctypes.byref(problem), self.data.DevInst, 0)
        running = (status == CR_SUCCESS and bool(flags.value & DN_STARTED)
                   and not flags.value & (DN_HAS_PROBLEM | DN_NEED_RESTART))
        return running, f"CONFIGRET {status:#x}, flags {flags.value:#x}, problem {problem.value}"

    def uninstall(self) -> bool:
        """Device Manager's "Uninstall device" without deleting any driver
        package (admin). Returns whether Windows wants a reboot."""
        newdev = ctypes.WinDLL("newdev", use_last_error=True)
        newdev.DiUninstallDevice.argtypes = [
            wintypes.HWND, ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.DWORD,
            ctypes.POINTER(wintypes.BOOL)]
        newdev.DiUninstallDevice.restype = wintypes.BOOL
        need_reboot = wintypes.BOOL(False)
        if not newdev.DiUninstallDevice(None, self.handle, ctypes.byref(self.data), 0, ctypes.byref(need_reboot)):
            raise ModeError(f"DiUninstallDevice failed (Windows error {ctypes.get_last_error()})")
        return bool(need_reboot.value)

    def restart(self) -> tuple[bool, str]:
        """Start the device with its new driver (admin). Returns (done, details).

        DiInstallDevice alone left Windows asking for a reboot on 2026-11-30:
        the Bluetooth stack did not start on the card. First `pnputil
        /restart-device`; if that is refused, remove the device and scan for
        hardware changes (Device Manager's way), noting who vetoed the removal.
        """
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        restart = subprocess.run(["pnputil", "/restart-device", self.instance_id],
                                 capture_output=True, text=True, timeout=60, creationflags=flags)
        details = f"restart-device exit {restart.returncode}: {(restart.stdout + restart.stderr).strip()}"
        logger.info(details)
        if restart.returncode == 0:
            return True, details
        cfgmgr = ctypes.WinDLL("cfgmgr32", use_last_error=True)
        cfgmgr.CM_Query_And_Remove_SubTreeW.argtypes = [
            wintypes.DWORD, ctypes.POINTER(ctypes.c_int), wintypes.LPWSTR, wintypes.ULONG, wintypes.ULONG]
        veto_type = ctypes.c_int(0)
        veto_name = ctypes.create_unicode_buffer(MAX_PATH)
        status = cfgmgr.CM_Query_And_Remove_SubTreeW(self.data.DevInst, ctypes.byref(veto_type), veto_name,
                                                     MAX_PATH, 0x1 | 0x2)  # no UI, no restart
        removed = f"remove: CONFIGRET {status:#x}, veto type {veto_type.value}, vetoed by {veto_name.value!r}"
        logger.info(removed)
        scan = subprocess.run(["pnputil", "/scan-devices"], capture_output=True, text=True, timeout=60,
                              creationflags=flags)
        logger.info("scan-devices exit %s", scan.returncode)
        return status == 0, f"{details}; {removed}"

    def close(self) -> None:
        if self.handle not in (None, INVALID_HANDLE_VALUE):
            self.api.SetupDiDestroyDriverInfoList(self.handle, ctypes.byref(self.data), SPDIT_COMPATDRIVER)
            self.api.SetupDiDestroyDeviceInfoList(self.handle)
            self.handle = None


def pick_option(mode: str, options: list[DriverOption]) -> DriverOption:
    """The package for `mode`, or ModeError. Only two kinds are ever accepted."""
    if mode == "le":
        found = [o for o in options if o.provider.lower() == "libwdi" and o.winusb
                 and (o.inf_class or "").lower() == "usbdevice"]
        if not found:
            raise ModeError("no WinUSB (libwdi) package for the card; run Zadig once (docs/STAGE1_GUIDE.md)")
    elif mode == "windows":
        found = [o for o in options if o.provider.lower().startswith("intel")
                 and (o.inf_class or "").lower() == "bluetooth"]
        if not found:
            raise ModeError("no Intel Bluetooth package for the card in the driver store")
    else:
        raise ModeError(f"unknown mode {mode!r}")
    return max(found, key=lambda o: tuple(int(p) for p in o.version.split(".")))


def winusb_package_available() -> bool:
    """Whether the driver store has the WinUSB (libwdi) package for the
    present card, i.e. Zadig ran once and `le` mode works without it.
    SetupAPI only, no admin."""
    try:
        card = _CardDevice()
    except (OSError, ModeError):
        return False
    try:
        pick_option("le", card.options)
        return True
    except ModeError:
        return False
    finally:
        card.close()


def describe_options() -> dict[str, Any]:
    card = _CardDevice()
    try:
        return {"instance_id": card.instance_id, "card": card.model.label if card.model else None,
                "options": [dataclasses.asdict(o) for o in card.options]}
    finally:
        card.close()


def scan_for_hardware() -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    scan = subprocess.run(["pnputil", "/scan-devices"], capture_output=True, text=True, timeout=60,
                          creationflags=flags)
    logger.info("scan-devices exit %s", scan.returncode)


KEEP_START_TIMEOUT_S = 20.0


def _switch_keeping_entries(mode: str) -> dict[str, Any] | None:
    """Switch on the same device entry: disable the card (until the next
    reboot at most), install the package for `mode` on it, enable it again.

    - Towards Windows Bluetooth, the paired devices under the card
      (headphones, mouse, ...) keep their device entries, so Windows only
      starts them again. After an uninstall (`_windows_fresh`) Windows sets
      each of them up as a new device, with Windows Update driver searches:
      21-45 s on 2026-11-30/12-01, during which adding a device in Windows'
      Bluetooth settings did not work (FINDINGS).
    - Towards LE Audio, a Bluetooth device in use (headphones playing audio)
      makes Windows refuse to stop its Bluetooth stack. DiInstallDevice on
      the running card then set WinUSB but left Intel's stack running until a
      reboot (2026-12-01 22:29, vetoed by the Bose's audio endpoint). The
      disable asks first: refused means nothing changes (SwitchBlocked).

    Returns None if a later step fails; the card is enabled again, and the
    caller falls back to the older way."""
    card = _CardDevice()
    disabled = False
    try:
        option = pick_option(mode, card.options)
        status = card.disable()
        logger.info("keeping the device entries: disable %s -> CONFIGRET %#x", card.instance_id, status)
        if status == CR_REMOVE_VETOED:
            raise SwitchBlocked(BLOCKED_MESSAGES[mode])
        if status != CR_SUCCESS:
            return None
        disabled = True
        reboot = card.install(option)
        logger.info("installed %s %s (%s) on the disabled card; reboot needed: %s",
                    option.provider, option.version, option.inf_name, reboot)
        status = card.enable()
        disabled = False
        logger.info("enable -> CONFIGRET %#x", status)
        if status != CR_SUCCESS:
            return None
        deadline = time.monotonic() + KEEP_START_TIMEOUT_S
        details = ""
        while time.monotonic() < deadline:
            time.sleep(0.5)
            running, details = card.started()
            if running and current_mode() == mode:
                # Running without a problem: whatever DiInstallDevice said, no reboot is needed.
                logger.info("%s runs on the same device entry (%s)", option.provider, details)
                return {"mode": mode, "driver": f"{option.provider} {option.version} ({option.inf_name})",
                        "reboot_needed": False, "details": "kept the device entries (disable, install, enable)"}
        logger.warning("the card did not start on %s within %.0f s (%s)", option.provider,
                       KEEP_START_TIMEOUT_S, details)
        return None
    except SwitchBlocked:
        raise
    except (ModeError, OSError) as error:
        logger.warning("keeping the device entries did not work: %s", error)
        return None
    finally:
        if disabled:
            logger.info("enable again -> CONFIGRET %#x", card.enable())
        card.close()


def _windows_fresh() -> dict[str, Any] | None:
    """Windows mode the way docs/ROLLBACK.md does it by hand: uninstall the
    card's device entry (all driver packages stay) and scan for hardware.
    Windows then installs its best-ranked driver for the card, Intel's
    (rank 00FF0000 against libwdi's 00FF0001), like for any USB adapter
    plugged in. On 2026-11-30 a direct WinUSB -> Intel DiInstallDevice left
    Windows wanting a reboot instead. Returns None if Windows picked
    something else, so the caller installs Intel's package directly."""
    card = _CardDevice()
    try:
        option = pick_option("windows", card.options)
        logger.info("uninstalling the device entry of %s (driver packages stay)", card.instance_id)
        reboot = card.uninstall()
    finally:
        card.close()
    scan_for_hardware()
    for _ in range(30):
        time.sleep(1.0)
        if current_mode() == "windows":
            return {"mode": "windows", "driver": f"{option.provider} {option.version} (best ranked)",
                    "reboot_needed": reboot, "details": "uninstalled the device entry and scanned"}
        if current_mode() == "le":
            break
    logger.warning("after the scan the card is not on the Intel driver")
    return None


def install_mode(mode: str) -> dict[str, Any]:
    """Elevated: install the package for `mode` on the card."""
    if not is_admin():
        raise ModeError("installing a driver needs admin rights")
    result = _switch_keeping_entries(mode)
    if result is not None:
        return result
    if mode == "windows":
        logger.info("falling back to uninstalling the device entry")
        result = _windows_fresh()
        if result is not None:
            return result
    logger.info("falling back to installing on the running card")
    card = _CardDevice()
    try:
        option = pick_option(mode, card.options)
        logger.info("installing %s %s (%s) on %s", option.provider, option.version,
                    option.inf_name, card.instance_id)
        reboot = card.install(option)
        if reboot:
            restarted, details = card.restart()
            reboot = not restarted
        else:
            details = "started by DiInstallDevice"
    finally:
        card.close()
    return {"mode": mode, "driver": f"{option.provider} {option.version} ({option.inf_name})",
            "reboot_needed": reboot, "details": details}


# --- Elevation ----------------------------------------------------------------

def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


def pythonw() -> str:
    path = Path(sys.executable).with_name("pythonw.exe")
    return str(path if path.is_file() else Path(sys.executable))


def run_elevated(arguments: list[str]) -> None:
    """Start `python -m leaudio.card_mode <arguments>` elevated (UAC prompt)."""
    params = subprocess.list2cmdline(["-m", "leaudio.card_mode", *arguments])
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", pythonw(), params, str(APP_DIR), 0)
    if result <= 32:
        raise ModeError("the admin prompt was declined" if result == 5 else f"could not start elevated ({result})")


def _powershell(script: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        env=dict(os.environ, **env), capture_output=True, text=True, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def tasks_allowed() -> tuple[bool, str]:
    """Whether prompt-free switching (the scheduled tasks) is safe for this
    copy: only the installed app, in a folder that only administrators can
    change. Else (False, why), and every switch asks for admin rights."""
    if not PACKAGED:
        return False, "a developer checkout (its code and .venv can be changed without admin rights)"
    return acl.install_protected(APP_DIR)


def task_names(sid: str) -> dict[str, str]:
    """The switch tasks of the account `sid`, per mode. A task runs as the
    account that set it up (`-UserId`, interactive), so each account of a
    per-machine install needs its own pair: under one pair of fixed names,
    a second account's setup re-registered them for itself, and the first
    account's switches then waited for a task that runs only while the
    other account is logged on."""
    return {mode: f"{name} ({sid})" for mode, name in TASK_NAMES.items()}


def _task_executables(names: list[str] | None = None) -> list[str]:
    """What the tasks in TASK_PATH run: all of them, or those named `names`."""
    result = _powershell(
        "$tasks = @(Get-ScheduledTask -TaskPath $env:AZ_PATH -ErrorAction SilentlyContinue); "
        "if ($env:AZ_NAMES) { $wanted = $env:AZ_NAMES.Split('|'); "
        "$tasks = @($tasks | Where-Object { $wanted -contains $_.TaskName }) }; "
        "$tasks | ForEach-Object { $_.Actions | ForEach-Object { $_.Execute } }",
        AZ_PATH=TASK_PATH, AZ_NAMES="|".join(names or []))
    return [line.strip().strip('"') for line in result.stdout.splitlines() if line.strip()]


def _same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def tasks_installed() -> bool:
    """Whether this account's two switch tasks (task_names) exist and run
    this copy's Python. A task that runs another copy does not count, so
    the next switch registers them again for this one (one UAC prompt)."""
    names = task_names(acl.current_user_sid())
    return tasks_run_this_python(_task_executables(list(names.values())), pythonw())


def tasks_run_this_python(executables: list[str], python: str) -> bool:
    found = [line.strip().strip('"') for line in executables if line.strip()]
    return len(found) >= len(TASK_NAMES) and all(_same_file(path, python) for path in found)


def install_tasks() -> None:
    """Elevated: two on-demand tasks that run the switch with highest
    privileges. Only through setup_tasks(), which checks that they may exist."""
    script = (
        "$p = New-ScheduledTaskPrincipal -UserId \"$env:USERDOMAIN\\$env:USERNAME\" "
        "-LogonType Interactive -RunLevel Highest; "
        "$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew; "
        "foreach ($m in 'le','windows') { "
        "  $name = if ($m -eq 'le') { $env:AZ_LE } else { $env:AZ_WIN }; "
        "  $a = New-ScheduledTaskAction -Execute $env:AZ_PY -Argument \"-m leaudio.card_mode switch $m\" "
        "-WorkingDirectory $env:AZ_DIR; "
        "  Register-ScheduledTask -TaskPath $env:AZ_PATH -TaskName $name -Action $a -Principal $p "
        "-Settings $s -Description "
        "'LE Audio for Windows: switch the Bluetooth card driver (Intel AX211/AX210/BE200 only)' "
        "-Force | Out-Null }; "
        # The pair under the bare names (before 2026-12-06): this account's
        # or another's, which registers its own pair at its next switch.
        "foreach ($old in $env:AZ_OLD.Split('|')) { "
        "  Get-ScheduledTask -TaskPath $env:AZ_PATH -TaskName $old -ErrorAction SilentlyContinue | "
        "Unregister-ScheduledTask -Confirm:$false }"
    )
    names = task_names(acl.current_user_sid())  # setup_tasks checked: the account that asked
    result = _powershell(script, AZ_PY=pythonw(), AZ_DIR=str(APP_DIR), AZ_PATH=TASK_PATH,
                         AZ_LE=names["le"], AZ_WIN=names["windows"], AZ_OLD="|".join(TASK_NAMES.values()))
    if result.returncode != 0:
        raise ModeError(f"could not register the tasks: {result.stderr.strip()[:300]}")
    _remove_task_folders(OLD_TASK_PATHS)  # the old ones would run a module that no longer exists


def setup_tasks(for_sid: str | None) -> str:
    """Elevated: register the tasks if this copy may have them (tasks_allowed)
    and the account that accepted the prompt is the one that asked (`for_sid`):
    with a standard account an administrator types their password into the
    prompt, and tasks for that administrator would not switch for the user.
    Otherwise remove the ones an older version registered for this copy."""
    allowed, why = tasks_allowed()
    if not allowed:
        remove_tasks_of_this_copy()
        return f"no prompt-free switching: {why}"
    if for_sid is None or for_sid != acl.current_user_sid():
        return ("no prompt-free switching: the administrator who accepted the prompt is not the user "
                "who asked, so each switch asks for admin rights")
    install_tasks()
    return "registered the switch tasks"


def remove_tasks() -> None:
    _remove_task_folders((TASK_PATH, *OLD_TASK_PATHS))


def remove_tasks_of_this_copy() -> None:
    """Elevated, for a copy that must not have tasks (a checkout): remove the
    tasks that run its Python (registered by an older version) and the
    pre-rename ones, which ran a checkout too."""
    if any(_same_file(path, pythonw()) for path in _task_executables()):
        logger.info("removing the switch tasks of this copy (%s)", APP_DIR)
        remove_tasks()
    else:
        _remove_task_folders(OLD_TASK_PATHS)


def _remove_task_folders(paths: tuple[str, ...]) -> None:
    script = ("foreach ($path in $env:AZ_PATHS.Split('|')) { "
              "Get-ScheduledTask -TaskPath $path -ErrorAction SilentlyContinue | "
              "Unregister-ScheduledTask -Confirm:$false }")
    _powershell(script, AZ_PATHS="|".join(paths))


def run_task(mode: str) -> None:
    """Start this account's switch task for `mode` (task_names)."""
    result = _powershell("Start-ScheduledTask -TaskPath $env:AZ_PATH -TaskName $env:AZ_NAME",
                         AZ_PATH=TASK_PATH, AZ_NAME=task_names(acl.current_user_sid())[mode])
    if result.returncode != 0:
        raise ModeError(f"could not start the switch task: {result.stderr.strip()[:300]}")


# --- Requests from the user side ---------------------------------------------------

def _write_result(result: dict[str, Any]) -> None:
    result["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    write_text_atomic(RESULT_PATH, json.dumps(result, indent=2))


def _read_result(since: float) -> dict[str, Any] | None:
    """The elevated side's result if written after `since`. Windows stamps
    file times with a coarse clock (up to ~16 ms behind time.time()), so a
    result written right away can look older: one second of slack."""
    try:
        if RESULT_PATH.stat().st_mtime < since - 1.0:
            return None
        return json.loads(RESULT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def request(mode: str, timeout: float = 45.0) -> str:
    """Switch the card to `mode` (from a normal, unelevated process).

    Uses the scheduled task if this copy may have one (tasks_allowed) and it
    is registered; else one UAC prompt, which for such a copy also registers
    the tasks, so the next switch needs none. Waits until Windows reports the
    new driver. Returns a message; raises ModeError.
    """
    if mode not in MODES:
        raise ModeError(f"unknown mode {mode!r}")
    if current_mode() == mode and not restart_pending():  # pending: a half-done switch, run it again
        return f"Already in {MODES[mode]} mode"
    started = time.time()
    if is_admin():
        _switch_here(mode)
    else:
        allowed, why = tasks_allowed()
        if allowed and tasks_installed():
            run_task(mode)
        else:
            if not allowed:
                logger.info("switching with an admin prompt: %s", why)
            command = "setup-and-switch" if allowed else "switch"
            run_elevated([command, mode, "--for-sid", acl.current_user_sid()])
    while time.time() - started < timeout:
        time.sleep(1.0)
        result = _read_result(started)
        if result is not None and result.get("error"):
            raise ModeError(result["error"])
        pending = restart_pending()  # the new driver is set, the old one still runs
        if current_mode() == mode and not pending:
            return f"Switched to {MODES[mode]}."
        if result is not None and (result.get("reboot_needed") or pending):
            return f"The driver for {MODES[mode]} is installed; restart Windows to finish the switch."
    raise ModeError(f"the card did not switch to {MODES[mode]} within {timeout:.0f} s "
                    f"(log: {LOG_PATH})")


def _switch_here(mode: str) -> None:
    try:
        _write_result(install_mode(mode))
    except Exception as error:  # noqa: BLE001 - reported back through the result file
        logger.exception("switch to %s failed", mode)
        _write_result({"mode": mode, "error": str(error)})


def _setup_logging() -> None:
    """The elevated side's log, in ADMIN_DIR (next to the code it runs)."""
    ADMIN_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOG_PATH, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Switch the Bluetooth card between LE Audio and Windows Bluetooth.")
    parser.add_argument("command", choices=["status", "le", "windows", "setup", "remove-setup",
                                            "switch", "setup-and-switch"])
    parser.add_argument("mode", nargs="?", choices=sorted(MODES))
    parser.add_argument("--for-sid", help=argparse.SUPPRESS)  # the account that asked for the setup
    args = parser.parse_args(argv)
    elevated_side = args.command in ("switch", "setup-and-switch") or (
        args.command in ("setup", "remove-setup") and is_admin())
    if elevated_side:
        _setup_logging()
    else:
        logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if args.command in ("switch", "setup-and-switch"):  # the elevated side
        if args.mode is None:
            parser.error("switch needs a mode")
        try:
            if args.command == "setup-and-switch":
                logger.info("setup: %s", setup_tasks(args.for_sid))
            elif not PACKAGED:
                remove_tasks_of_this_copy()
        except Exception:  # noqa: BLE001 - the switch itself still matters more
            logger.exception("setting up the switch tasks failed")
        _switch_here(args.mode)
        return
    if args.command == "status":
        mode = current_mode()
        allowed, why = tasks_allowed()
        print(f"Mode: {MODES.get(mode or '', 'unknown (' + driver_check.read_state().kind + ')')}")
        print(f"Prompt-free switching: {'set up' if allowed and tasks_installed() else 'not set up'}"
              f"{'' if allowed else f' (not for this copy: {why})'}")
        described = describe_options()
        print(f"Card: {described['card']} ({described['instance_id']})")
        for option in described["options"]:
            print(f"  {option['provider']:<18} {option['version']:<14} class={option['inf_class']} "
                  f"winusb={option['winusb']}  {option['inf_path']}")
        return
    if args.command == "setup":
        if is_admin():
            print(setup_tasks(args.for_sid or acl.current_user_sid()))
            return
        allowed, why = tasks_allowed()
        if not allowed:
            print(f"Prompt-free switching is only for the installed app (Program Files): {why}. "
                  "Each switch asks for admin rights instead.", file=sys.stderr)
            sys.exit(1)
        run_elevated(["setup", "--for-sid", acl.current_user_sid()])
        print("Asked Windows for admin rights; accept the prompt.")
        return
    if args.command == "remove-setup":
        if is_admin():
            remove_tasks()
        else:
            run_elevated(["remove-setup"])
            print("Asked Windows for admin rights; accept the prompt.")
        return
    try:
        print(request(args.command))
    except ModeError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
