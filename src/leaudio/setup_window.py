"""The tray's setup guide (tkinter, in the UI thread: ui.py, like pair_window).

The one-time steps a new user goes through, each with a live check:

1. The Bluetooth card on the WinUSB driver: Zadig, the user's own admin
   step (we only explain it; CLAUDE.md safety rules). Once Zadig has run,
   the tray's Card mode switches by itself.
2. Intel's firmware: downloaded from linux-firmware at the pinned commit
   after the user has read and accepted Intel's licence.
3. A Windows playback device to capture: VB-CABLE renamed to "LE Audio"
   (recommended), or any existing output picked from a list.
4. Headphones paired (opens the pairing window).

The tray opens it at start while a step is missing (`needed`) and from its
menu ("Setup guide...").
"""

from __future__ import annotations

import dataclasses
import logging
import os
import queue
import subprocess
import threading
import webbrowser
from typing import Any

from leaudio import audio_output, card_mode, cards, fetch_firmware, headphones, pair_window, paths, ui

logger = logging.getLogger(__name__)

ZADIG_URL = "https://zadig.akeo.ie/"
VB_CABLE_URL = "https://vb-audio.com/Cable/"
CHECK_EVERY_S = 4.0
_open = threading.Lock()  # one window at a time


@dataclasses.dataclass
class Checks:
    card: str  # le, windows-ready, windows, missing, several, other, unknown (see read_card)
    firmware: bool
    device: str  # the playback device the service captures (Config.device)
    device_found: bool
    outputs: list[str]  # active playback devices, to pick one
    saved: list[str]  # names of saved headphones
    card_model: cards.CardModel | None = None  # the present card, when there is exactly one


@dataclasses.dataclass
class Step:
    title: str
    done: bool
    text: str
    actions: list[tuple[str, str]]  # (button label, action key for the window)


def read_card() -> tuple[str, cards.CardModel | None]:
    """(state, model of the present card). States: le: on WinUSB (ready).
    windows-ready: Windows Bluetooth mode, but Zadig ran once, so the tray can
    switch. windows: Intel driver and no WinUSB package yet (Zadig needed).
    missing: none of cards.KNOWN. several: more than one of them (the app
    refuses to pick). other: another driver."""
    try:
        card = card_mode.present_card()
    except card_mode.SeveralCards:
        return "several", None
    except (OSError, card_mode.ModeError):
        return "unknown", None
    if card is None:
        return "missing", None
    kind = card.service.lower()
    if kind == "winusb":
        return "le", card.model
    if kind in card_mode.WINDOWS_SERVICES:
        return ("windows-ready" if card_mode.winusb_package_available() else "windows"), card.model
    return "other", card.model


def read_checks(service: Any) -> Checks:
    """Everything the guide shows. Needs COM in this thread (audio_output.com_thread)."""
    device = service.config.device
    try:
        outputs = audio_output.output_names()
    except Exception:  # noqa: BLE001 - no audio service, COM trouble: show the step as open
        logger.exception("could not list the playback devices")
        outputs = []
    card, model = read_card()
    return Checks(
        card=card,
        card_model=model,
        firmware=fetch_firmware.is_ready(paths.FIRMWARE_DIR),
        device=device,
        device_found=any(audio_output.name_matches(device, name) for name in outputs),
        outputs=outputs,
        saved=[entry.name for entry in headphones.load(service.state_dir)],
    )


def needed(checks: Checks) -> bool:
    """Whether to open the guide at start: a step the app cannot work without."""
    card_ok = checks.card in ("le", "windows-ready", "unknown")
    return not (card_ok and checks.firmware and checks.device_found and checks.saved)


def _untested_note(model: cards.CardModel | None) -> str:
    if model is None or model.tested:
        return ""
    return (f"\nSupport for the {model.name} is experimental: nobody has tried it with this app yet. "
            "Please tell us how it works (GitHub issue, \"Compatibility report\").")


def _zadig_usb_id(model: cards.CardModel | None) -> str:
    """What the USB ID boxes in Zadig must show: this PC's card, else any known one."""
    if model is not None:
        return f"8087 and {model.pid:04X}"
    return "8087 and " + " or ".join(f"{m.pid:04X} ({m.name})" for m in cards.KNOWN)


def steps(checks: Checks) -> list[Step]:
    card_ready = checks.card == "le"
    model = checks.card_model
    note = _untested_note(model)
    result = []

    if card_ready:
        name = model.name if model is not None else "Intel card"
        card = Step("1. Bluetooth card", True,
                    f"The {name} is on the WinUSB driver and ready for LE Audio.{note}", [])
    elif checks.card == "windows-ready":
        card = Step("1. Bluetooth card", True,
                    "The card is in Windows Bluetooth mode (Windows' own Bluetooth uses it). "
                    f"Switch to LE Audio here or in the tray menu > Card mode.{note}",
                    [("Switch to LE Audio", "switch-le")])
    elif checks.card == "windows":
        card = Step("1. Bluetooth card", False,
                    "Windows' own Bluetooth uses the card now. This app needs it on the WinUSB driver, "
                    "a one-time step with the free tool Zadig (it asks for admin rights):\n"
                    "  a. Download Zadig from its website and run it.\n"
                    "  b. Menu Options > tick List All Devices.\n"
                    f"  c. Pick \"Intel(R) Wireless Bluetooth(R)\". The USB ID boxes must show {_zadig_usb_id(model)} "
                    "(third box empty). Anything else: stop, it could be your keyboard.\n"
                    "  d. On the right of the green arrow choose WinUSB, click Replace Driver, wait for success.\n"
                    "While the card is on WinUSB, Windows' own Bluetooth is off; tray menu > Card mode "
                    f"switches back in a few seconds whenever you need it.{note}",
                    [("Open the Zadig website", "zadig")])
    elif checks.card == "missing":
        card = Step("1. Bluetooth card", False,
                    f"No supported Intel Bluetooth card found: {cards.supported_text()}. "
                    "If your PC has one: is Bluetooth switched on in Windows or the BIOS? Try a restart.", [])
    elif checks.card == "several":
        card = Step("1. Bluetooth card", False,
                    "More than one supported Intel Bluetooth card is present. This app works only when "
                    "exactly one is: it never guesses which device to change. Unplug the extra one "
                    "(a USB adapter, for example), then Check again.", [])
    elif checks.card == "other":
        card = Step("1. Bluetooth card", False,
                    "The card uses a driver this app cannot use (not WinUSB, not Intel's). Run Zadig again "
                    "and choose WinUSB (not libusbK or libusb-win32).", [("Open the Zadig website", "zadig")])
    else:
        card = Step("1. Bluetooth card", False, "Could not ask Windows about the card; try Check again.", [])
    result.append(card)

    if checks.firmware:
        result.append(Step("2. Intel firmware", True,
                           "Downloaded. It is loaded into the card's memory at every start; "
                           "nothing is written to the card.", []))
    else:
        result.append(Step("2. Intel firmware", False,
                           "The card needs Intel's Bluetooth firmware, loaded into its memory at every start "
                           "(nothing is written to the card). It comes from the Linux firmware collection at "
                           "kernel.org (about 17 MB) under Intel's licence, which you read and accept first.",
                           [("Read the licence and download", "firmware")]))

    if checks.device_found:
        result.append(Step("3. Sound output", True,
                           f"Windows plays to \"{checks.device}\"; the app sends that to your headphones. "
                           "In the tray menu, 'Switch Windows output automatically' makes it the default "
                           "while the headphones are connected.", []))
    else:
        result.append(Step("3. Sound output", False,
                           f"Windows needs a sound output for the headphones (now looking for \"{checks.device}\"). "
                           "Recommended: the free virtual cable VB-CABLE. Install it (admin, then restart), and in "
                           "Control Panel > Sound > Playback rename \"CABLE Input\" to \"LE Audio\", set it to "
                           "48000 Hz (Advanced tab) and turn Audio enhancements off.\n"
                           "Or use an output you do not otherwise listen to (for example Realtek Digital Output "
                           "with nothing plugged in): pick it below.",
                           [("Open the VB-CABLE website", "vbcable"), ("Open Sound settings", "sound"),
                            ("Use the output picked below", "use-output")]))

    if checks.saved:
        result.append(Step("4. Headphones", True,
                           "Paired: " + ", ".join(checks.saved) + ". Take them out of the case or switch "
                           "them on and they connect.", [("Pair more headphones...", "pair")]))
    else:
        text = "Put your LE Audio headphones in pairing mode and pair them."
        if not (card_ready and checks.firmware):
            text += " (Needs steps 1 and 2 first.)"
        result.append(Step("4. Headphones", False, text, [("Pair new headphones...", "pair")]))
    return result


def open_if_needed(service: Any) -> None:
    """At tray start (its own thread): open the guide if a step is missing."""
    try:
        audio_output.com_thread()
        checks = read_checks(service)
    except Exception:  # noqa: BLE001 - never stop the tray for this
        logger.exception("setup check failed")
        return
    logger.info("setup check: %s", checks)
    if needed(checks):
        open_window(service, checks)


def open_window(service: Any, checks: Checks | None = None) -> None:
    """Show the guide (returns at once; nothing happens if it is open)."""
    if not _open.acquire(blocking=False):
        return
    ui.call(_build, service, checks)


def _guide_path() -> Any:
    return paths.APP_DIR / "docs" / "INSTALL.md"


def _open_file(path: Any) -> None:
    try:
        os.startfile(path)  # noqa: S606
    except OSError:
        subprocess.Popen(["notepad.exe", str(path)])  # noqa: S603, S607


def _build(app_root: Any, service: Any, first: Checks | None) -> None:  # noqa: C901 - one window
    """In the UI thread: build the window; it lives until Close."""
    import tkinter as tk
    from tkinter import scrolledtext, ttk

    try:
        root = tk.Toplevel(app_root)
        root.title("Set up LE Audio for Windows")
        root.geometry("640x700")
        root.minsize(520, 480)
        outer = ttk.Frame(root, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, wraplength=600, justify="left", text=(
            "A few one-time steps. Each one is checked by itself; this window updates as you go. "
            "You can close it and open it again from the tray icon's menu > Setup guide.")).pack(anchor="w")
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True, pady=8)
        output_choice = tk.StringVar(root)
        results: queue.Queue[Checks] = queue.Queue()
        closing = threading.Event()
        recheck = threading.Event()
        download = {"running": False, "line": "", "error": ""}
        shown: list[Any] = [None]

        def checker() -> None:
            audio_output.com_thread()
            while not closing.is_set():
                try:
                    results.put(read_checks(service))
                except Exception:  # noqa: BLE001
                    logger.exception("setup check failed")
                recheck.wait(CHECK_EVERY_S)
                recheck.clear()

        def start_download() -> None:
            def work() -> None:
                download.update(running=True, error="", line="Starting...")

                def log(text: str, error: bool) -> None:
                    download["line"] = text.strip()
                    (logger.warning if error else logger.info)("firmware: %s", text.strip())

                try:
                    fetch_firmware.fetch(paths.FIRMWARE_DIR, log=log)
                    service.request_reconnect()  # load the card now instead of at the next retry
                except BaseException as error:  # noqa: BLE001 - SystemExit from fetch, network errors
                    download["error"] = f"Download failed: {error}"
                download["running"] = False
                recheck.set()

            threading.Thread(target=work, name="leaudio-firmware", daemon=True).start()

        def licence_dialog() -> None:
            dialog = tk.Toplevel(root)
            dialog.title("Intel firmware licence")
            dialog.geometry("600x520")
            dialog.transient(root)
            ttk.Label(dialog, padding=(10, 10, 10, 4), wraplength=570, justify="left", text=(
                "Intel's Bluetooth firmware is Intel's software under this licence "
                "(linux-firmware, LICENSES/LICENCE.ibt_firmware). Download it only if you accept it.")).pack(
                anchor="w")
            text = scrolledtext.ScrolledText(dialog, wrap="word", height=20)
            text.pack(fill="both", expand=True, padx=10)
            text.insert("end", "Loading the licence from kernel.org...")
            text.configure(state="disabled")
            row = ttk.Frame(dialog, padding=10)
            row.pack(fill="x")
            accept = ttk.Button(row, text="Accept and download", state="disabled",
                                command=lambda: (dialog.destroy(), start_download()))
            accept.pack(side="left")
            ttk.Button(row, text="Cancel", command=dialog.destroy).pack(side="right")
            loaded: queue.Queue[str] = queue.Queue()

            def fetch_text() -> None:
                try:
                    loaded.put(fetch_firmware.licence_text())
                except Exception as error:  # noqa: BLE001
                    loaded.put(f"!Could not load the licence: {error}")

            def show_text() -> None:
                if not dialog.winfo_exists():  # Cancel before the licence arrived
                    return
                try:
                    value = loaded.get_nowait()
                except queue.Empty:
                    dialog.after(200, show_text)
                    return
                text.configure(state="normal")
                text.delete("1.0", "end")
                text.insert("end", value.lstrip("!"))
                text.configure(state="disabled")
                if not value.startswith("!"):
                    accept.configure(state="normal")

            threading.Thread(target=fetch_text, daemon=True).start()
            dialog.after(200, show_text)

        def act(key: str) -> None:
            if key == "zadig":
                webbrowser.open(ZADIG_URL)
            elif key == "vbcable":
                webbrowser.open(VB_CABLE_URL)
            elif key == "sound":
                subprocess.Popen(["control", "mmsys.cpl"])  # noqa: S603, S607
            elif key == "switch-le":
                service.request_mode("le")
            elif key == "firmware":
                licence_dialog()
            elif key == "use-output" and output_choice.get():
                service.set_device(output_choice.get())
            elif key == "pair":
                pair_window.open_window(service)
            root.after(1500, recheck.set)

        def render(checks: Checks) -> None:
            for child in body.winfo_children():
                child.destroy()
            for step in steps(checks):
                box = ttk.LabelFrame(body, text=step.title, padding=8)
                box.pack(fill="x", pady=4)
                state = "Done" if step.done else "To do"
                tk.Label(box, text=state, fg="#1a7f37" if step.done else "#c62828",
                         font=("Segoe UI", 9, "bold")).pack(anchor="w")
                ttk.Label(box, text=step.text, wraplength=580, justify="left").pack(anchor="w", pady=(2, 4))
                if step.title.startswith("2.") and (download["running"] or download["error"]):
                    ttk.Label(box, text=download["error"] or f"Downloading: {download['line']}",
                              wraplength=580).pack(anchor="w")
                row = ttk.Frame(box)
                row.pack(fill="x")
                for label, key in step.actions:
                    if key == "use-output":
                        values = [name for name in checks.outputs]
                        combo = ttk.Combobox(row, textvariable=output_choice, values=values, state="readonly",
                                             width=34)
                        combo.pack(side="left", padx=(0, 6), pady=(4, 0))
                    button = ttk.Button(row, text=label, command=lambda k=key: act(k))
                    if key == "firmware" and download["running"]:
                        button.configure(state="disabled")
                    if key == "pair" and not (checks.card == "le" and checks.firmware):
                        button.configure(state="disabled")
                    button.pack(side="left", padx=(0, 6), pady=(4, 0))

        last: list[Checks | None] = [None]

        def poll() -> None:
            if closing.is_set():
                return
            while True:
                try:
                    last[0] = results.get_nowait()
                except queue.Empty:
                    break
            key = (last[0], dict(download))  # redraw on a new check or a download progress line
            if last[0] is not None and key != shown[0]:
                shown[0] = key
                render(last[0])
            root.after(300, poll)

        def close() -> None:
            if closing.is_set():
                return
            closing.set()
            recheck.set()
            root.destroy()
            _open.release()

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Check again", command=recheck.set).pack(side="left")
        if _guide_path().is_file():
            ttk.Button(buttons, text="Open the full guide",
                       command=lambda: _open_file(_guide_path())).pack(side="left", padx=6)
        ttk.Button(buttons, text="Close", command=close).pack(side="right")
        root.protocol("WM_DELETE_WINDOW", close)
        if first is not None:
            results.put(first)
        threading.Thread(target=checker, name="leaudio-setup-check", daemon=True).start()
        root.after(100, poll)
        root.lift()
    except BaseException:
        _open.release()
        raise
