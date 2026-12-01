"""Shortcuts to the tray app, all with the app icon (appicon.py):

- Startup folder: start at login (tray menu "Start with Windows"). No admin
  rights and no scheduled task: Windows starts everything in shell:startup
  when the user logs in. Removing the shortcut undoes it.
- Start menu (Programs): created by the tray when missing, so the app is
  found by typing its name in Start.
- Desktop: tray menu "Desktop shortcut".
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

from leaudio import appicon
from leaudio.paths import REPO_ROOT

SHORTCUT_NAME = "LE Audio for Windows.lnk"
OLD_SHORTCUT_NAMES = ("AZ100 LE Audio.lnk",)  # before the rename (2026-12-01)


def programs_dir() -> Path:
    """The user's Start menu programs folder."""
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def startup_dir() -> Path:
    return programs_dir() / "Startup"


def desktop_dir() -> Path:
    """The user's desktop, wherever it is (often moved into OneDrive)."""
    buffer = ctypes.create_unicode_buffer(260)
    try:
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buffer) == 0:  # CSIDL_DESKTOPDIRECTORY
            return Path(buffer.value)
    except (AttributeError, OSError):
        pass
    return Path(os.environ.get("USERPROFILE", "~")).expanduser() / "Desktop"


def start_menu_path() -> Path:
    return programs_dir() / SHORTCUT_NAME


def desktop_path() -> Path:
    return desktop_dir() / SHORTCUT_NAME


def shortcut_path() -> Path:
    return startup_dir() / SHORTCUT_NAME


def target() -> Path:
    """The windowless launcher pip made for leaudio-tray, next to this Python."""
    return Path(sys.executable).parent / "leaudio-tray.exe"


def is_enabled() -> bool:
    return shortcut_path().is_file()


def make_shortcut(path: Path) -> None:
    """A shortcut at `path` that starts the tray app, with the app icon."""
    exe = target()
    if not exe.is_file():
        raise FileNotFoundError(f"{exe} not found; run scripts/setup.ps1 first")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Values go in through the environment, so no quoting problems in the script.
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:AZ_LNK); "
        "$s.TargetPath = $env:AZ_TARGET; $s.WorkingDirectory = $env:AZ_DIR; "
        "$s.IconLocation = $env:AZ_ICON; "
        "$s.Description = 'Low-latency LE Audio headphones on Windows'; $s.Save()"
    )
    env = dict(os.environ, AZ_LNK=str(path), AZ_TARGET=str(exe), AZ_DIR=str(REPO_ROOT),
               AZ_ICON=f"{appicon.ensure_icon()},0")
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env, check=True, capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def enable() -> None:
    make_shortcut(shortcut_path())


def ensure_start_menu() -> bool:
    """Put the app in the Start menu if it is not there. Returns whether it
    was added."""
    if start_menu_path().is_file():
        return False
    make_shortcut(start_menu_path())
    return True


def has_desktop_shortcut() -> bool:
    return desktop_path().is_file()


def set_desktop_shortcut(on: bool) -> None:
    if on:
        make_shortcut(desktop_path())
    else:
        desktop_path().unlink(missing_ok=True)


def disable() -> None:
    shortcut_path().unlink(missing_ok=True)


def migrate() -> bool:
    """Replace a Startup shortcut from before the rename with the new one
    (the old one points at an exe that no longer exists). Returns whether
    one was replaced."""
    old = [startup_dir() / name for name in OLD_SHORTCUT_NAMES if (startup_dir() / name).is_file()]
    if not old:
        return False
    enable()
    for path in old:
        path.unlink(missing_ok=True)
    return True
