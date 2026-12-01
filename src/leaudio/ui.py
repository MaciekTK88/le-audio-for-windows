"""One thread for all of the tray's windows (tkinter).

Tk must be created, used and freed in one thread. A `tk.Tk` freed in another
thread makes Tcl abort the whole process, and Python's cyclic garbage
collector frees objects in whatever thread happens to run it. That crashed
the installed app on 2026-12-01 (APPCRASH in tcl86t.dll, exception
0x80000003): each window had its own `tk.Tk` in its own thread, and the
`gc.collect()` at a stream start, in the service's thread, freed the pairing
window that had just closed.

So the app has one hidden root for its whole run, in one thread that runs
its main loop. Windows are `Toplevel`s of that root, built in that thread
through `call`. Other threads never touch Tk; they hand over data through
queues that the windows poll with `after`. `stop` (at quit) closes
everything and frees Tk in this thread.
"""

from __future__ import annotations

import gc
import logging
import queue
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

THREAD_NAME = "leaudio-ui"
_calls: queue.Queue[tuple[Callable[..., Any] | None, tuple[Any, ...]]] = queue.Queue()
_lock = threading.Lock()
_thread: threading.Thread | None = None


def call(function: Callable[..., Any], *args: Any) -> None:
    """Run `function(root, *args)` in the UI thread (started the first time).
    Returns at once."""
    _start()
    _calls.put((function, args))


def stop(timeout: float = 3.0) -> None:
    """Close every window and free Tk in the UI thread (at quit)."""
    with _lock:
        thread = _thread
    if thread is not None and thread.is_alive():
        _calls.put((None, ()))
        thread.join(timeout)


def _start() -> None:
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        ready = threading.Event()
        _thread = threading.Thread(target=_main, args=(ready,), name=THREAD_NAME, daemon=True)
        _thread.start()
    ready.wait(10)


def _main(ready: threading.Event) -> None:
    try:
        _loop(ready)
    except Exception:  # noqa: BLE001 - no windows then, but the tray goes on
        logger.exception("the window thread stopped")
    finally:
        ready.set()
        # The windows' objects are in reference cycles (closures); free them
        # here, in Tk's own thread, now that _loop's frame is gone.
        gc.collect()


def _loop(ready: threading.Event) -> None:
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    try:
        from leaudio import appicon

        root.iconbitmap(default=str(appicon.ICON_PATH))  # every window gets the app icon
    except (tk.TclError, OSError):
        pass
    ready.set()

    def pump() -> None:
        while True:
            try:
                function, args = _calls.get_nowait()
            except queue.Empty:
                break
            if function is None:
                root.quit()
                return
            try:
                function(root, *args)
            except Exception:  # noqa: BLE001 - one window failing must not stop the others
                logger.exception("could not open a window")
        root.after(50, pump)

    root.after(0, pump)
    root.mainloop()
    root.destroy()
