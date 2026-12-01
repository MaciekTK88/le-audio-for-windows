"""The tray's "Pair new headphones" window (tkinter, in the UI thread: ui.py).

It asks the service to pause streaming and list LE Audio devices in pairing
mode (Service.start_pairing), shows them, and pairs the one the user picks
(Service.pairing_command). Closing it ends pairing; the service then looks
for all saved headphones again.
"""

from __future__ import annotations

import threading
from typing import Any

from leaudio import ui

_open = threading.Lock()  # one window at a time


def open_window(service: Any) -> None:
    """Show the window (returns at once; nothing happens if one is open)."""
    if not _open.acquire(blocking=False):
        return
    ui.call(_build, service)


def _build(app_root: Any, service: Any) -> None:
    """In the UI thread: build the window; it lives until Close."""
    import tkinter as tk
    from tkinter import ttk

    try:
        root = tk.Toplevel(app_root)
        root.title("Pair new headphones")
        root.geometry("460x380")
        root.minsize(380, 300)
        root.attributes("-topmost", True)
        frame = ttk.Frame(root, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, wraplength=430, justify="left", text=(
            "Put your LE Audio headphones or earbuds in pairing mode "
            "(see their manual; for earbuds usually: in the case, lid open, hold the button). "
            "They appear below; pick them and click Pair. Earbuds pair as a set.")).pack(anchor="w")
        listbox = tk.Listbox(frame, height=9, activestyle="dotbox")
        listbox.pack(fill="both", expand=True, pady=8)
        status = ttk.Label(frame, text="Starting...", wraplength=430, justify="left")
        status.pack(anchor="w")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(8, 0))
        addresses: list[str] = []

        def pair() -> None:
            selection = listbox.curselection()
            if selection:
                service.pairing_command("pair", addresses[selection[0]])

        def again() -> None:
            service.pairing_command("scan")

        closed = [False]

        def close() -> None:
            if closed[0]:
                return
            closed[0] = True
            service.pairing_command("stop")
            root.destroy()
            _open.release()

        pair_button = ttk.Button(buttons, text="Pair", command=pair, state="disabled")
        pair_button.pack(side="left")
        again_button = ttk.Button(buttons, text="Search again", command=again)
        again_button.pack(side="left", padx=6)
        ttk.Button(buttons, text="Close", command=close).pack(side="right")
        root.protocol("WM_DELETE_WINDOW", close)
        listbox.bind("<<ListboxSelect>>", lambda _e: pair_button.configure(
            state="normal" if listbox.curselection() and phase[0] == "scanning" else "disabled"))
        listbox.bind("<Double-Button-1>", lambda _e: pair())
        phase = ["starting"]
        shown: list[tuple[str, str]] = []

        def refresh() -> None:
            if closed[0]:
                return
            state = service.pairing_state
            if state is not None:
                phase[0] = state.phase
                status.configure(text=state.message)
                rows = [(f.address, f"{f.name}{'  (earbud of a set)' if f.in_set else ''}   {f.rssi} dBm")
                        for f in state.found]
                if rows != shown and state.phase == "scanning":
                    selected = addresses[listbox.curselection()[0]] if listbox.curselection() else None
                    shown[:] = rows
                    addresses[:] = [a for a, _ in rows]
                    listbox.delete(0, "end")
                    for _address, text in rows:
                        listbox.insert("end", text)
                    if selected in addresses:
                        listbox.selection_set(addresses.index(selected))
                busy = state.phase in ("pairing", "starting")
                pair_button.configure(state="normal" if listbox.curselection() and state.phase == "scanning"
                                      else "disabled")
                again_button.configure(state="disabled" if busy or state.phase == "scanning" else "normal")
            root.after(400, refresh)

        service.start_pairing()
        root.after(400, refresh)
        root.lift()
        root.focus_force()
    except BaseException:
        _open.release()
        raise
