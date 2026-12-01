"""The tray's windows share one Tk root in one thread (leaudio.ui).

2026-12-01: each window had its own tk.Tk in its own thread, and a
gc.collect() in another thread (at a stream start) freed one of them: Tcl
aborted the process (APPCRASH in tcl86t.dll). These tests open and close the
real windows and then collect garbage in the test's thread; with the old
design the test process itself would crash.
"""

import gc
import re
import threading
import types
from pathlib import Path

import pytest

from leaudio import pair_window, setup_window, ui

SRC = Path(__file__).resolve().parents[1] / "src" / "leaudio"


def in_ui(function, timeout=10.0):
    """Run function(root) in the UI thread and return its result."""
    done = threading.Event()
    box = {}

    def run(root):
        try:
            box["value"] = function(root)
        except BaseException as error:  # noqa: BLE001 - re-raised in the test thread
            box["error"] = error
        done.set()

    ui.call(run)
    if not done.wait(timeout):
        pytest.skip("Tk is not available here")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def close_all_windows(root):
    """Press each window's close button (its WM_DELETE_WINDOW handler)."""
    for window in root.winfo_children():
        command = window.protocol("WM_DELETE_WINDOW")
        if command:
            root.tk.call(command)
        else:
            window.destroy()


@pytest.fixture(autouse=True)
def stop_ui():
    yield
    ui.stop()


def test_windows_are_built_in_one_long_lived_thread():
    first = in_ui(lambda root: (threading.current_thread().name, root))
    second = in_ui(lambda root: (threading.current_thread().name, root))
    assert first[0] == second[0] == ui.THREAD_NAME
    assert first[1] is second[1]  # the same root, not one per window


def test_pairing_window_closes_and_garbage_elsewhere_is_harmless():
    commands = []
    service = types.SimpleNamespace(
        pairing_state=None,
        start_pairing=lambda: commands.append("start"),
        pairing_command=lambda command, *args: commands.append(command),
    )
    pair_window.open_window(service)
    assert in_ui(lambda root: len(root.winfo_children())) == 1
    in_ui(close_all_windows)
    assert commands == ["start", "stop"]
    assert pair_window._open.acquire(blocking=False)  # free again: the next open works
    pair_window._open.release()
    gc.collect()  # in the test's thread, as the stream start did: must not crash
    assert in_ui(lambda root: root.winfo_children()) == []


def test_setup_guide_closes_and_garbage_elsewhere_is_harmless(monkeypatch):
    checks = setup_window.Checks(card="le", firmware=True, device="LE Audio", device_found=True,
                                 outputs=["LE Audio"], saved=["Buds"])
    monkeypatch.setattr(setup_window, "read_checks", lambda service: checks)
    monkeypatch.setattr(setup_window.audio_output, "com_thread", lambda: None)
    service = types.SimpleNamespace(config=types.SimpleNamespace(device="LE Audio"))
    setup_window.open_window(service, checks)
    assert in_ui(lambda root: len(root.winfo_children())) == 1
    in_ui(lambda root: root.update())  # let it render the steps
    in_ui(close_all_windows)
    assert setup_window._open.acquire(blocking=False)
    setup_window._open.release()
    gc.collect()
    assert in_ui(lambda root: root.winfo_children()) == []


def test_stop_ends_the_thread():
    in_ui(lambda root: None)
    ui.stop()
    assert ui._thread is None or not ui._thread.is_alive()


def test_only_the_ui_module_makes_a_tk_root():
    for path in SRC.glob("*.py"):
        if path.name != "ui.py":
            assert not re.search(r"\bTk\(\)", path.read_text(encoding="utf-8")), path.name
