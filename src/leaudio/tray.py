"""LE Audio for Windows: the tray app (`leaudio-tray`, no console window).

A headphones icon in the notification area: blue while streaming, grey while
waiting for the headphones, amber while connecting, red when something needs
the user (card not on WinUSB, no playback device, ...). The menu shows
the status and has: switch the Windows output automatically, start with
Windows, reconnect, open the log, quit. The work happens in leaudio.service
in a second thread. Log: reports/leaudio-tray.log.
"""

from __future__ import annotations

import asyncio
import ctypes
import faulthandler
import io
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import warnings
from typing import Any

from leaudio import autostart, card_mode, earbuds_info, pair_window, setup_window, ui
from leaudio.appicon import COLORS, icon_image  # noqa: F401 - also used by the tests
from leaudio.paths import REPORTS_DIR
from leaudio.service import AUDIO_MODES, Config, Service, Status

logger = logging.getLogger("leaudio.tray")

LOG_PATH = REPORTS_DIR / "leaudio-tray.log"
MUTEX_NAME = "Local\\le-audio-for-windows-tray"
# A notification's text holds at most 255 characters (NOTIFYICONDATAW.szInfo,
# 256 with the terminating zero); pystray fails on a longer one.
NOTIFICATION_MAX = 255
# Set by `leaudio-tray --quit` (the installer and uninstaller): the running
# tray quits as from its menu (closes the stream, gives the output back).
QUIT_EVENT_NAME = "Local\\le-audio-for-windows-quit"
SYNCHRONIZE = 0x00100000
EVENT_MODIFY_STATE = 0x0002
class _LogStream(io.TextIOBase):
    """stdout/stderr into the log (pythonw has none)."""

    def __init__(self, level: int) -> None:
        self.level = level
        self._buffer = ""

    def write(self, text: str) -> int:
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.strip():
                logging.getLogger("leaudio.output").log(self.level, line)
        return len(text)


def saved_headphones_items(pystray: Any, saved: list[Any], forget: Any) -> list[Any]:
    """The "Saved headphones" submenu. pystray accepts actions with at most
    two parameters (icon, item), so each Forget gets its own closure."""
    def forget_action(entry: Any) -> Any:
        return lambda _icon, _item: forget(entry)

    if not saved:
        return [pystray.MenuItem("(none yet)", None, enabled=False)]
    items = []
    for entry in saved:
        label = f"{entry.name} ({len(entry.members)} earbuds)" if len(entry.members) > 1 else entry.name
        items.append(pystray.MenuItem(label, pystray.Menu(pystray.MenuItem("Forget", forget_action(entry)))))
    return items


_ADDRESS = re.compile(r"\b(?:[0-9A-Fa-f]{2}([:-])){5}([0-9A-Fa-f]{2})\b")


def notification_text(text: str) -> str:
    """`text`, cut at a word to fit a Windows notification."""
    if len(text) <= NOTIFICATION_MAX:
        return text
    cut = text[:NOTIFICATION_MAX - 1].rsplit(" ", 1)[0]
    return cut.rstrip(" ,.:;(") + "…"


def mask_addresses(text: str) -> str:
    """Bluetooth addresses with all but the last two bytes hidden
    ("AA:BB:CC:DD:EE:0F" -> "XX:XX:XX:XX:EE:0F"): enough to tell two earbuds
    apart, not enough to identify someone's headphones. People attach this
    log to public bug reports ("Open log")."""
    def mask(match: re.Match[str]) -> str:
        separator = match.group(1)
        last_two = match.group(0)[-5:]
        return separator.join(["XX"] * 4) + separator + last_two

    return _ADDRESS.sub(mask, text)


class _MaskingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return mask_addresses(super().format(record))  # messages, tracebacks, Bumble's own lines


def setup_logging() -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(_MaskingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("bumble").setLevel(logging.WARNING)
    # Bumble marks its CIG/CIS central API as experimental; it works for us.
    warnings.filterwarnings("ignore", "Only for testing", FutureWarning)
    sys.stdout = _LogStream(logging.INFO)
    sys.stderr = _LogStream(logging.WARNING)
    # A crash in native code (Tcl, a driver, ...) ends the process before
    # logging can say anything; faulthandler writes every thread's Python
    # stack to this file first (2026-12-01: a Tcl abort left no trace).
    try:
        crash_log = open(REPORTS_DIR / "leaudio-crash.log", "a", encoding="utf-8")  # noqa: SIM115 - open for life
        crash_log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} started (pid {os.getpid()})\n")
        crash_log.flush()
        faulthandler.enable(crash_log, all_threads=True)
    except OSError:
        logger.exception("could not set up the crash log")


def single_instance() -> Any:
    """A named mutex; None if another leaudio-tray already holds it."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def quit_event() -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.restype = ctypes.c_void_p
    return kernel32.CreateEventW(None, False, False, QUIT_EVENT_NAME)


def wait_for_quit_request(event: Any, on_quit: Any) -> None:
    """Thread: call on_quit() when another process sets the quit event."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    if kernel32.WaitForSingleObject(event, 0xFFFFFFFF) == 0:  # WAIT_OBJECT_0
        logger.info("quit requested by another process")
        on_quit()


def is_running() -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, MUTEX_NAME)
    if not handle:
        return False
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    return True


def request_quit(timeout: float = 30.0) -> bool:
    """Ask a running tray to quit and wait until it has. Returns whether no
    tray runs any more."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenEventW.restype = ctypes.c_void_p
    handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, QUIT_EVENT_NAME)
    if not handle:
        return not is_running()
    kernel32.SetEvent(ctypes.c_void_p(handle))
    kernel32.CloseHandle(ctypes.c_void_p(handle))
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if not is_running():
            return True
        time.sleep(0.25)
    return False


def message_box(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "LE Audio for Windows", 0x40)


def main(argv: list[str] | None = None) -> None:
    import pystray

    args = sys.argv[1:] if argv is None else argv
    if "--quit" in args:  # no window, no message: used by the installer
        sys.exit(0 if request_quit() else 1)
    if single_instance() is None:
        message_box("LE Audio for Windows is already running (see the notification area).")
        return
    setup_logging()
    logger.info("starting (%s)", sys.executable)
    try:
        if autostart.migrate():
            logger.info("moved the Start with Windows shortcut to the new name")
        if autostart.ensure_start_menu():
            logger.info("added %s to the Start menu", autostart.SHORTCUT_NAME)
    except Exception:  # noqa: BLE001 - not worth stopping for
        logger.exception("could not update the app's shortcuts")
    config = Config.load(earbuds_info.STATE_DIR)
    icon = pystray.Icon("le-audio-for-windows", icon_image("starting"), "LE Audio for Windows: starting")

    def on_status(status: Status) -> None:
        icon.icon = icon_image(status.state)
        icon.title = f"LE Audio: {status.text}"[:127]
        icon.update_menu()

    service = Service(config, earbuds_info.STATE_DIR, on_status)

    quitting = threading.Event()

    def run_service() -> None:
        while not quitting.is_set():
            try:
                asyncio.run(service.run())
            except BaseException:  # noqa: BLE001 - never leave the app without a service
                logger.exception("service stopped unexpectedly")
            if not quitting.is_set():
                on_status(Status("error", "Restarting after an error (see the log)"))
                quitting.wait(5)

    worker = threading.Thread(target=run_service, name="leaudio-service", daemon=True)
    quit_requested = quit_event()

    def toggle_auto_switch(_icon: Any, _item: Any) -> None:
        service.set_auto_switch(not config.auto_switch)

    def toggle_autostart(_icon: Any, _item: Any) -> None:
        try:
            if autostart.is_enabled():
                autostart.disable()
            else:
                autostart.enable()
        except Exception as error:  # noqa: BLE001
            logger.exception("start with Windows")
            message_box(f"Could not change 'Start with Windows': {error}")
        icon.update_menu()

    def toggle_desktop(_icon: Any, _item: Any) -> None:
        try:
            autostart.set_desktop_shortcut(not autostart.has_desktop_shortcut())
        except Exception as error:  # noqa: BLE001
            logger.exception("desktop shortcut")
            message_box(f"Could not change the desktop shortcut: {error}")
        icon.update_menu()

    def quit_app(_icon: Any, _item: Any) -> None:
        def stop() -> None:
            quitting.set()
            service.request_stop()
            worker.join(20)  # closes the stream, gives the Windows output back
            icon.stop()

        threading.Thread(target=stop, name="leaudio-quit", daemon=True).start()

    def windows_mode(_item: Any = None) -> bool:
        return service.mode == "windows"

    def toggle_bluetooth(_icon: Any, _item: Any) -> None:
        service.set_bluetooth(not config.bluetooth_on)

    def open_windows_bluetooth(_icon: Any, _item: Any) -> None:
        os.startfile("ms-settings:bluetooth")  # noqa: S606

    def show_status(tray_icon: Any, _item: Any) -> None:
        """Left click in LE Audio mode: say what the app is doing. Harmless on
        purpose: the left click used to turn our Bluetooth on/off, and one
        click right after a card switch stopped the stream (2026-12-02). The
        on/off switch is the menu's Bluetooth item."""
        try:
            tray_icon.remove_notification()
            tray_icon.notify(notification_text(service.status.text), "LE Audio for Windows")
        except Exception:  # noqa: BLE001 - a notification is not worth an error
            logger.exception("could not show the status notification")

    def confirm_forget(entry: Any) -> None:
        def ask() -> None:
            text = f"Forget {entry.name}? You can pair them again later."
            if ctypes.windll.user32.MessageBoxW(None, text, "LE Audio for Windows", 0x4 | 0x20) == 6:  # yes
                service.forget(entry.members)

        threading.Thread(target=ask, daemon=True).start()

    def saved_items() -> Any:
        return saved_headphones_items(pystray, service.saved_headphones(), confirm_forget)

    def audio_mode_item(mode: str) -> Any:
        return pystray.MenuItem(AUDIO_MODES[mode].label, lambda _i, _m: service.set_audio_mode(mode),
                                checked=lambda _item: config.audio_mode == mode, radio=True)

    def mode_item(mode: str) -> Any:
        return pystray.MenuItem(card_mode.MODES[mode], lambda _i, _m: service.request_mode(mode),
                                checked=lambda _item: service.mode == mode, radio=True)

    icon.menu = pystray.Menu(
        pystray.MenuItem(lambda _item: service.status.text, None, enabled=False),
        pystray.Menu.SEPARATOR,
        # The left click (the default item, hidden): the status in LE Audio
        # mode, Windows' Bluetooth settings in Windows mode. Never an on/off.
        pystray.MenuItem("Show status", show_status, default=lambda _item: not windows_mode(), visible=False),
        pystray.MenuItem("Bluetooth", toggle_bluetooth, checked=lambda _item: config.bluetooth_on,
                         visible=lambda _item: not windows_mode()),
        pystray.MenuItem("Release headphones for phone", lambda _i, _m: service.release_for_phone(),
                         visible=lambda _item: not windows_mode() and config.bluetooth_on,
                         enabled=lambda _item: not service.released_for_phone and service.pairing_state is None),
        pystray.MenuItem("Reconnect headphones", lambda _i, _m: service.request_reconnect(),
                         visible=lambda _item: not windows_mode() and config.bluetooth_on),
        pystray.MenuItem("Open Windows Bluetooth settings", open_windows_bluetooth,
                         default=windows_mode, visible=windows_mode),
        pystray.MenuItem("Pair new headphones...", lambda _i, _m: pair_window.open_window(service),
                         visible=lambda _item: not windows_mode()),
        pystray.MenuItem("Setup guide...", lambda _i, _m: setup_window.open_window(service)),
        pystray.MenuItem("Saved headphones", pystray.Menu(saved_items),
                         visible=lambda _item: not windows_mode()),
        pystray.MenuItem("Audio mode", pystray.Menu(*(audio_mode_item(m) for m in AUDIO_MODES)),
                         visible=lambda _item: not windows_mode()),
        pystray.MenuItem("Card mode", pystray.Menu(mode_item("le"), mode_item("windows"))),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Switch Windows output automatically", toggle_auto_switch,
                         checked=lambda _item: config.auto_switch),
        pystray.MenuItem("Start with Windows", toggle_autostart,
                         checked=lambda _item: autostart.is_enabled()),
        pystray.MenuItem("Desktop shortcut", toggle_desktop,
                         checked=lambda _item: autostart.has_desktop_shortcut()),
        pystray.MenuItem("Open log", lambda _i, _m: os.startfile(LOG_PATH)),  # noqa: S606
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", quit_app),
    )

    def setup(tray: Any) -> None:
        tray.visible = True
        worker.start()
        if quit_requested:
            threading.Thread(target=wait_for_quit_request, args=(quit_requested, lambda: quit_app(None, None)),
                             name="leaudio-quit-request", daemon=True).start()
        if "--no-setup-guide" not in args:
            threading.Thread(target=setup_window.open_if_needed, args=(service,),
                             name="leaudio-setup-check", daemon=True).start()

    icon.run(setup)
    ui.stop()  # close the windows and free Tk in its own thread
    logger.info("stopped")


if __name__ == "__main__":
    main()
