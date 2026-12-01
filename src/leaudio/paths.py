"""Shared paths and constants."""

from __future__ import annotations

import os
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
FIRMWARE_DIR = REPO_ROOT / "firmware"
REPORTS_DIR = REPO_ROOT / "reports"

# Intel AX211 Bluetooth card. Always open it by VID:PID, never by device index,
# so nothing else can be opened by mistake.
CARD_VID = 0x8087
CARD_PID = 0x0033
CARD_TRANSPORT = f"usb:{CARD_VID:04X}:{CARD_PID:04X}"


def use_project_firmware_dir() -> None:
    """Make Bumble's Intel driver look for firmware only in firmware/.

    Otherwise Bumble searches the app data dir, its own package dir and the
    current directory, which is confusing with the Microsoft Store Python.
    """
    os.environ["BUMBLE_INTEL_FIRMWARE_DIR"] = str(FIRMWARE_DIR)
