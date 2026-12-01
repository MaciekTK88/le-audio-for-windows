"""Shared paths and constants.

The app runs in one of two ways:

- From a checkout (developers, `scripts/setup.ps1`): the code and `.venv` in
  the repository, data next to them in `firmware/`, `reports/` and `state/`
  (all three in .gitignore).
- Packaged (`scripts/build_app.ps1`, `docs/INSTALL.md`): Python and the code
  in the install folder (Program Files, read-only for the user), with
  `leaudio-app.json` next to python.exe; data per user in
  `%LOCALAPPDATA%\\LE Audio for Windows\\` with the same three folders.

`LEAUDIO_DATA_DIR` moves the data folder (tests, trying a build without
touching the real pairing keys).
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
from typing import Any

APP_NAME = "LE Audio for Windows"
APP_MARKER = "leaudio-app.json"  # build info, written by scripts/build_app.ps1

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def read_app_info(prefix: pathlib.Path) -> dict[str, Any] | None:
    """The packaged app's build info (version, commit, ...) from `prefix`
    (the folder of its python.exe), or None for a checkout."""
    try:
        info = json.loads((prefix / APP_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


APP_INFO = read_app_info(pathlib.Path(sys.prefix))
PACKAGED = APP_INFO is not None
# Install folder of the packaged app (its Python is in python\), else the checkout.
APP_DIR = pathlib.Path(sys.prefix).resolve().parent if PACKAGED else REPO_ROOT


def data_dir(packaged: bool = PACKAGED) -> pathlib.Path:
    override = os.environ.get("LEAUDIO_DATA_DIR")
    if override:
        return pathlib.Path(override)
    if packaged:
        local = os.environ.get("LOCALAPPDATA") or str(pathlib.Path.home() / "AppData" / "Local")
        return pathlib.Path(local) / APP_NAME
    return REPO_ROOT


DATA_DIR = data_dir()
FIRMWARE_DIR = DATA_DIR / "firmware"
REPORTS_DIR = DATA_DIR / "reports"
STATE_DIR = DATA_DIR / "state"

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
