"""Clean-up for the packaged app's uninstaller.

packaging/installer.iss runs `python.exe -m leaudio.uninstall` (elevated,
like the uninstaller) before it deletes the files:

1. Quit the running tray app (it holds the card and may have switched the
   Windows output).
2. If the card is on WinUSB, ask whether to give it back to Windows
   Bluetooth (recommended: otherwise Windows has no Bluetooth until the
   user does it in Device Manager, docs/ROLLBACK.md). The user's answer is
   the user's own driver change.
3. Remove the card-mode scheduled tasks.
4. Remove this user's Startup and desktop shortcuts to this install.
5. Ask whether to delete the user's data (pairing keys, settings, firmware,
   logs in %LOCALAPPDATA%\\LE Audio for Windows).

--silent (silent uninstall): no questions; the card goes back to Windows
Bluetooth, the data stays. Never fails the uninstall: problems are logged
to %TEMP%\\leaudio-uninstall.log (`log_path`).
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from leaudio import autostart, card_mode, paths, tray

logger = logging.getLogger(__name__)

TITLE = "Uninstall LE Audio for Windows"
MB_YESNO, MB_ICONQUESTION, MB_DEFBUTTON2, IDYES = 0x4, 0x20, 0x100, 6
LOG_NAME = "leaudio-uninstall.log"


def ask(text: str, default_no: bool = False) -> bool:
    flags = MB_YESNO | MB_ICONQUESTION | (MB_DEFBUTTON2 if default_no else 0)
    return ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags) == IDYES


def user_data_dir() -> Path:
    """The installed app's data folder of the account running the
    uninstaller, from Windows' known folder. Not paths.DATA_DIR: that follows
    LEAUDIO_DATA_DIR and LOCALAPPDATA, and an environment variable any
    program of the user can set must not decide what an admin process
    deletes. (With a standard account, the administrator who accepted the
    prompt runs this: then it is that administrator's folder, and the user's
    own data stays; docs/INSTALL.md.)"""
    return paths.local_app_data() / paths.APP_NAME


def log_path() -> Path:
    """The account's own Temp folder (%TEMP% by default), from Windows'
    LocalAppData known folder: like user_data_dir, not from the TEMP
    variable, which any program of the user can point elsewhere."""
    return paths.local_app_data() / "Temp" / LOG_NAME


def open_log(path: Path) -> TextIO | None:
    """A new, empty log file at `path`, or None if that cannot be made.

    This process is elevated and the folder is the user's: a file waiting
    there, or a link planted in its place, is removed (which deletes only
    the link) and the log is created only if nothing is there any more
    (exclusive create), so the admin process never writes through a link
    into some other file."""
    try:
        path.unlink(missing_ok=True)
        return open(path, "x", encoding="utf-8")  # noqa: SIM115 - the log, open until the process ends
    except OSError:
        return None


def run(silent: bool, ask: Callable[[str, bool], bool] = ask) -> list[str]:
    """The clean-up; returns what was done (also logged)."""
    done = []

    def step(name: str, action: Callable[[], str | None]) -> None:
        try:
            result = action()
        except Exception:  # noqa: BLE001 - the uninstall goes on
            logger.exception("%s failed", name)
            done.append(f"{name}: failed (see the log)")
            return
        if result:
            logger.info("%s: %s", name, result)
            done.append(f"{name}: {result}")

    step("tray", lambda: "quit" if tray.request_quit() else "still running")

    def card() -> str | None:
        if card_mode.current_mode() != "le":
            return None
        question = ("Give the Bluetooth card back to Windows Bluetooth?\n\n"
                    "Recommended. Otherwise Windows has no Bluetooth until you change the driver in "
                    "Device Manager yourself.")
        if not silent and not ask(question, False):
            return "left on WinUSB (user's choice)"
        result = card_mode.install_mode("windows")
        return f"switched to Windows Bluetooth ({result.get('driver')})"

    step("card", card)
    step("tasks", lambda: (card_mode.remove_tasks(), "removed")[1])
    step("shortcuts", lambda: ", ".join(str(p) for p in autostart.remove_shortcuts(paths.APP_DIR)) or None)

    def data() -> str | None:
        target = user_data_dir()
        if silent or not target.is_dir():
            return None
        if os.path.islink(target) or (os.stat(target, follow_symlinks=False).st_file_attributes
                                      & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return f"left {target} (it is a link)"
        question = (f"Also delete your settings, paired headphones and the downloaded firmware?\n\n"
                    f"{target}\n\nKeep them if you will install the app again.")
        if not ask(question, True):
            return None
        shutil.rmtree(target)
        return f"deleted {target}"

    step("data", data)
    return done


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Clean-up before uninstalling LE Audio for Windows.")
    parser.add_argument("--silent", action="store_true", help="no questions")
    args = parser.parse_args(argv)
    try:
        log = open_log(log_path())
    except OSError:  # the known folder could not be read
        log = None
    handler = logging.StreamHandler(log) if log is not None else logging.NullHandler()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[handler])
    logger.info("uninstall clean-up (%s, data %s, pid %s)", paths.APP_DIR, paths.DATA_DIR, os.getpid())
    run(args.silent)


if __name__ == "__main__":
    main()
