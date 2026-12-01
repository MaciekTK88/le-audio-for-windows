"""Shortcuts to the tray app, all with the app icon (appicon.py):

- Startup folder: start at login (tray menu "Start with Windows"). No admin
  rights and no scheduled task: Windows starts everything in shell:startup
  when the user logs in. Removing the shortcut undoes it.
- Start menu (Programs): created by the tray when missing, so the app is
  found by typing its name in Start.
- Desktop: tray menu "Desktop shortcut".

In the packaged app (paths.PACKAGED) the shortcuts start the bundled
pythonw.exe with `-m leaudio.tray`, and the installer owns the Start menu
entry (for all users), so the tray does not add its own.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

from leaudio import appicon, paths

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


def launcher(packaged: bool | None = None) -> tuple[Path, str]:
    """(program, arguments) that start the tray app without a console:
    the packaged app's pythonw.exe -m leaudio.tray, or in a checkout the
    windowless launcher pip made for leaudio-tray next to this Python."""
    if paths.PACKAGED if packaged is None else packaged:
        return Path(sys.prefix) / "pythonw.exe", "-m leaudio.tray"
    return Path(sys.executable).parent / "leaudio-tray.exe", ""


def target() -> Path:
    return launcher()[0]


def is_enabled() -> bool:
    return shortcut_path().is_file()


def make_shortcut(path: Path) -> None:
    """A shortcut at `path` that starts the tray app, with the app icon."""
    exe, arguments = launcher()
    if not exe.is_file():
        raise FileNotFoundError(f"{exe} not found; run scripts/setup.ps1 first")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Values go in through the environment, so no quoting problems in the script.
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:AZ_LNK); "
        "$s.TargetPath = $env:AZ_TARGET; $s.Arguments = $env:AZ_ARGS; $s.WorkingDirectory = $env:AZ_DIR; "
        "$s.IconLocation = $env:AZ_ICON; "
        "$s.Description = 'Low-latency LE Audio headphones on Windows'; $s.Save()"
    )
    env = dict(os.environ, AZ_LNK=str(path), AZ_TARGET=str(exe), AZ_ARGS=arguments, AZ_DIR=str(paths.APP_DIR),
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
    was added. The packaged app's installer has its own entry."""
    if paths.PACKAGED or start_menu_path().is_file():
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


def shortcut_target(path: Path) -> str | None:
    """The program a shortcut starts, or None if there is no shortcut."""
    if not path.is_file():
        return None
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "(New-Object -ComObject WScript.Shell).CreateShortcut($env:AZ_LNK).TargetPath"],
        env=dict(os.environ, AZ_LNK=str(path)), capture_output=True, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.stdout.strip() or None


def remove_shortcuts(app_dir: Path) -> list[Path]:
    """Uninstall: delete this user's Startup, Start menu and desktop
    shortcuts that start a program inside `app_dir` (a developer checkout's
    shortcuts stay). Returns the deleted ones."""
    removed = []
    for path in (shortcut_path(), start_menu_path(), desktop_path()):
        program = shortcut_target(path)
        if program and Path(program).resolve().is_relative_to(app_dir.resolve()):
            path.unlink(missing_ok=True)
            removed.append(path)
    return removed
