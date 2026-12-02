"""The always-on part of the tray app: card, earbuds, stream, reconnect.

    card up -> wait for the earbuds (out of the case) -> stream Windows audio
    (the headphones' playback device) to them -> an earbud goes back into the case
    -> close the stream -> wait again ...

Runs in its own thread with its own asyncio loop (`Service.run`); the tray
(leaudio.tray) shows `Service.status` and calls the thread-safe `request_*`
methods. The card stays loaded while the app runs; only errors on the card
itself restart it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
import types
from pathlib import Path
from typing import Any, Callable

from bumble import core
from bumble.device import Connection, Device

from leaudio import (
    audio_output, capture, card_mode, controls, earbuds_info, headphones, link, pairing, play, unicast,
)
from leaudio.paths import write_text_atomic

logger = logging.getLogger(__name__)

CONNECT_TRY_S = 4.0  # one connection attempt per earbud while waiting for them
SECOND_EARBUD_S = 8.0  # after one earbud connected, how long to wait for the other
REFUSED_RETRY_S = 300.0  # an earbud that refused our keys is tried again after this
CONFIG_NAME = "service.json"


@dataclasses.dataclass(frozen=True)
class AudioMode:
    label: str
    setting: str  # BAP LC3 setting (link.SETTINGS)
    retransmission_number: int | None  # None: the headphones' own preference
    max_transport_latency_ms: int | None
    depth: int  # SDUs queued per CIS
    buffer_ms: float  # jitter buffer target


# Same LC3 bitrate in all three (124 kbps per channel at 48 kHz). Measured on
# the AZ100 (docs/FINDINGS.md, 2026-11-30): RTN 2 / 8 ms gives 5.2 ms transport
# latency, the earbuds' own RTN 5 / 15 ms 12.7 ms with a second chance per SDU
# (FT 2); queue depth 2 adds one frame; 10 ms LC3 frames code a little better
# than 7.5 ms ones at the same bitrate.
AUDIO_MODES = {
    "low_latency": AudioMode("Low latency (games)", "48_5", 2, 8, 1, 15.0),
    "balanced": AudioMode("Balanced (fewer dropouts, +8 ms)", "48_5", None, None, 1, 15.0),
    # Not "better quality": the AZ100 takes at most 155 B per 10 ms (124 kbps per
    # channel), the same bitrate as 48_5. What this buys is fewer dropouts.
    "stable": AudioMode("Most stable (music, +25 ms)", "48_6", None, None, 2, 20.0),
}


@dataclasses.dataclass
class Config:
    device: str = "LE Audio"  # the playback device we capture (e.g. VB-Cable "CABLE Input", renamed)
    auto_switch: bool = True  # make it the Windows default output while streaming
    audio_mode: str = "low_latency"  # AUDIO_MODES
    earbud_controls: bool = True  # earbud buttons control Windows media (controls.py)
    cis_grace_ms: float = 1.5
    bluetooth_on: bool = True  # our own on/off switch (LE Audio mode)
    saved_defaults: dict[str, str] = dataclasses.field(default_factory=dict)

    @classmethod
    def load(cls, state_dir: Path) -> Config:
        path = state_dir / CONFIG_NAME
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        known = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def save(self, state_dir: Path) -> None:
        write_text_atomic(state_dir / CONFIG_NAME, json.dumps(dataclasses.asdict(self), indent=2))


@dataclasses.dataclass
class Status:
    # starting, waiting, connecting, streaming, off, windows (card in Windows
    # Bluetooth mode), switching, setup (needs the user), error, stopped
    state: str
    text: str


class Service:
    def __init__(
        self,
        config: Config,
        state_dir: Path = earbuds_info.STATE_DIR,
        on_status: Callable[[Status], None] | None = None,
    ) -> None:
        self.config = config
        self.state_dir = state_dir
        self.on_status = on_status
        self.status = Status("starting", "Starting")
        self.switch = audio_output.OutputSwitch(config.device, config.saved_defaults)
        self.last_session: dict[str, Any] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._session_stop: asyncio.Event | None = None
        self._wake: asyncio.Event | None = None
        self._pending_mode: str | None = None
        self._pairing_wanted = False
        self._pairing_commands: asyncio.Queue[tuple[str, str]] | None = None
        self.pairing_state: pairing.PairingState | None = None  # read by the pairing window
        self.current: headphones.Headphones | None = None  # what is connected or streaming
        self._streaming = False
        self.mode: str | None = None  # "le", "windows" or None (unknown), see card_mode
        # Members that refused our keys (reset, or paired elsewhere): skipped
        # until this time (time.monotonic) or until they are paired again.
        self._refused: dict[str, float] = {}

    # Called from the tray thread.
    def request_stop(self) -> None:
        self._call(self._do_stop)

    def request_reconnect(self) -> None:
        self._call(lambda: self._session_stop.set() if self._session_stop else None)

    def set_auto_switch(self, enabled: bool) -> None:
        self._call(lambda: self._do_auto_switch(enabled))

    def set_audio_mode(self, mode: str) -> None:
        """Low latency / balanced / stable: restarts the stream with it."""
        self._call(lambda: self._do_audio_mode(mode))

    @property
    def audio_mode(self) -> AudioMode:
        return AUDIO_MODES.get(self.config.audio_mode, AUDIO_MODES["low_latency"])

    def set_bluetooth(self, on: bool) -> None:
        """Our Bluetooth on/off: off closes the stream and lets go of the card."""
        self._call(lambda: self._do_bluetooth(on))

    def start_pairing(self) -> None:
        """Pause streaming and list headphones in pairing mode (pairing_state)."""
        self._call(self._do_start_pairing)

    def pairing_command(self, command: str, argument: str = "") -> None:
        """"pair" <address>, "scan" (again) or "stop" (close pairing)."""
        self._call(lambda: self._do_pairing_command(command, argument))

    def forget(self, members: list[str]) -> None:
        """Remove saved headphones (the entry with these members) and their bonds."""
        self._call(lambda: asyncio.ensure_future(self._forget(members)))

    def saved_headphones(self) -> list[headphones.Headphones]:
        return headphones.load(self.state_dir)

    def request_mode(self, mode: str) -> None:
        """Switch the card between LE Audio and Windows Bluetooth (card_mode)."""
        self._call(lambda: self._do_mode(mode))

    def set_device(self, name: str) -> None:
        """Capture another Windows playback device (setup guide)."""
        self._call(lambda: self._do_device(name))

    def _call(self, function: Callable[[], Any]) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(function)

    def _do_stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
        self._release()

    def _release(self) -> None:
        """Make the card session end soon and the main loop look again."""
        if self._session_stop is not None:
            self._session_stop.set()
        if self._wake is not None:
            self._wake.set()

    def _do_start_pairing(self) -> None:
        self._pairing_wanted = True
        self.pairing_state = pairing.PairingState(phase="starting", message="Starting...")
        if not self.config.bluetooth_on:
            self.config.bluetooth_on = True
            self._save()
        self._release()

    def _do_pairing_command(self, command: str, argument: str) -> None:
        if self._pairing_commands is not None:
            self._pairing_commands.put_nowait((command, argument))
        elif command == "stop":
            self._pairing_wanted = False  # closed before the card was ready
            self.pairing_state = None
            self._release()

    async def _forget(self, members: list[str]) -> None:
        gone = headphones.remove(self.state_dir, members)
        if gone is None:
            return
        keystore = earbuds_info.JsonKeyStore(
            namespace=earbuds_info.load_identity(self.state_dir)["address"],
            filename=str(self.state_dir / "keys.json"),
        )
        for member in gone.members:
            try:
                await keystore.delete(member)
            except Exception:  # noqa: BLE001 - no bond stored
                pass
        logger.info("forgot %s (%s)", gone.name, ", ".join(gone.members))
        for member in gone.members:
            self._refused.pop(member, None)
        if self.current is not None and set(self.current.members) & set(gone.members):
            self._release()

    def _is_refused(self, member: str) -> bool:
        return self._refused.get(member, 0.0) > time.monotonic()

    def _listening(self) -> bool:
        """Whether to look for and stream to saved headphones (not while pairing)."""
        return self._active() and not self._pairing_wanted

    def _do_audio_mode(self, mode: str) -> None:
        if mode in AUDIO_MODES and mode != self.config.audio_mode:
            self.config.audio_mode = mode
            self._save()
            if self._session_stop is not None:
                self._session_stop.set()  # the next stream uses the new mode

    def _do_bluetooth(self, on: bool) -> None:
        if on != self.config.bluetooth_on:
            logger.info("Bluetooth turned %s from the tray menu", "on" if on else "off")
        self.config.bluetooth_on = on
        self._save()
        self._release()

    def _do_device(self, name: str) -> None:
        if name and name != self.config.device:
            # Ending the stream restores the previous default output (saved ids, not names).
            self.config.device = name
            self.switch.name = name
            self._save()
            self._release()  # the next stream captures the new device

    def _do_mode(self, mode: str) -> None:
        # The same mode again finishes a half-done switch (driver set, old one still running).
        if mode in card_mode.MODES and (mode != self.mode or card_mode.restart_pending()):
            self._pending_mode = mode
            self._release()

    def _active(self) -> bool:
        """Whether the card session should go on."""
        assert self._stop is not None
        return not self._stop.is_set() and self.config.bluetooth_on and self._pending_mode is None

    def _do_auto_switch(self, enabled: bool) -> None:
        self.config.auto_switch = enabled
        if self._streaming:
            logger.info(self.switch.switch_to_output() if enabled else self.switch.restore())
        self._save()

    # The service thread.
    def _set(self, state: str, text: str) -> None:
        if (state, text) != (self.status.state, self.status.text):
            logger.info("status: %s: %s", state, text)
        self.status = Status(state, text)
        if self.on_status is not None:
            try:
                self.on_status(self.status)
            except Exception:  # noqa: BLE001 - the tray must not stop the service
                logger.exception("status callback failed")

    def _save(self) -> None:
        self.config.saved_defaults = dict(self.switch.saved)
        try:
            self.config.save(self.state_dir)
        except OSError as error:
            logger.warning("could not save the configuration: %r", error)

    async def _pause(self, seconds: float) -> None:
        """Sleep, but wake up for a stop, a toggle or a mode request."""
        assert self._stop is not None and self._wake is not None
        waiters = [asyncio.ensure_future(self._stop.wait()), asyncio.ensure_future(self._wake.wait())]
        try:
            await asyncio.wait(waiters, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            self._wake.clear()

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        audio_output.com_thread()
        if self.switch.saved:  # left switched by a crash or a shutdown
            logger.info("start: %s", self._restore_output())
        while not self._stop.is_set():
            if self._pending_mode is not None:
                await self._switch_mode(self._pending_mode)
                continue
            self.mode = await self._loop.run_in_executor(None, card_mode.current_mode)
            if self.mode == "windows":
                self._set("windows", "Windows Bluetooth mode (other Bluetooth devices)")
                await self._pause(10)  # notices a switch made elsewhere, e.g. Windows Update
                continue
            if not self.config.bluetooth_on:
                self._set("off", "Bluetooth off (tray menu > Bluetooth to turn it on)")
                await self._pause(60)
                continue
            try:
                await self._run_card()
            except link.SetupError as error:
                self._set("setup", str(error))
                await self._pause(15)
            except (Exception, asyncio.CancelledError) as error:  # noqa: BLE001 - keep going
                if isinstance(error, asyncio.CancelledError) and not unicast.cancelled_inside():
                    raise
                logger.exception("card session failed")
                self._set("error", f"Card error, restarting: {error!r}")
                await self._pause(5)
        self._set("stopped", "Stopped")

    async def _run_pairing(self, device: Device) -> None:
        """Scan and pair until the pairing window is closed."""
        self._set("pairing", "Pairing: put your headphones in pairing mode")
        flow = pairing.Pairing(device, on_change=self._pairing_changed)
        self.pairing_state = flow.state
        commands: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._pairing_commands = commands
        until = asyncio.Event()
        scan = asyncio.ensure_future(flow.scan(until))
        try:
            while self._active():
                getter = asyncio.ensure_future(commands.get())
                stopper = asyncio.ensure_future(self._stop.wait())
                await asyncio.wait([getter, stopper], return_when=asyncio.FIRST_COMPLETED)
                stopper.cancel()
                if not getter.done():
                    getter.cancel()
                    break
                command, argument = getter.result()
                if command == "stop":
                    break
                if command == "scan" and scan.done():
                    until = asyncio.Event()
                    scan = asyncio.ensure_future(flow.scan(until))
                elif command == "pair":
                    until.set()
                    await asyncio.gather(scan, return_exceptions=True)
                    try:
                        result = await flow.pair(argument)
                        headphones.add(self.state_dir, result)
                        for member in result.members:
                            self._refused.pop(member, None)
                        logger.info("paired %s: %s", result.name, ", ".join(result.members))
                    except Exception:  # noqa: BLE001 - shown in the window
                        logger.exception("pairing failed")
        finally:
            until.set()
            await asyncio.gather(scan, return_exceptions=True)
            self._pairing_commands = None
            self._pairing_wanted = False
            self.pairing_state = None

    def _pairing_changed(self, state: pairing.PairingState) -> None:
        self.pairing_state = state

    async def _switch_mode(self, mode: str) -> None:
        assert self._loop is not None
        label = card_mode.MODES[mode]
        self._set("switching", f"Switching to {label}... (accept the admin prompt if Windows shows one)")
        try:
            message = await self._loop.run_in_executor(None, card_mode.request, mode)
            logger.info(message)
        except card_mode.ModeError as error:
            logger.warning("mode switch failed: %s", error)
            self._pending_mode = None
            self._set("error", f"Could not switch to {label}: {error}")
            await self._pause(8)
            return
        finally:
            self._pending_mode = None
        if mode == "le" and not self.config.bluetooth_on:
            self.config.bluetooth_on = True  # switching to LE Audio means "use it"
            self._save()

    def _restore_output(self) -> str:
        message = self.switch.restore()
        self._save()
        return message

    def _playback_problem(self) -> str | None:
        if audio_output.find_output(self.config.device) is None:
            return (f"No playback device named {self.config.device!r}: tray menu > Setup guide "
                    "(VB-CABLE renamed to that name, or another output)")
        return None

    def _options(self) -> link.LinkOptions:
        mode = self.audio_mode
        return link.LinkOptions(
            setting=link.SETTINGS[mode.setting],
            state_dir=self.state_dir,
            retransmission_number=mode.retransmission_number,
            max_transport_latency_ms=mode.max_transport_latency_ms,
            ccids=(controls.CCID,) if self.config.earbud_controls else (),
        )

    async def _run_card(self) -> None:
        assert self._stop is not None
        options = self._options()
        self._set("starting", "Loading the Bluetooth card")
        server = controls.MediaControlServer() if self.config.earbud_controls else None
        services = controls.gatt_services(server) if server is not None else None
        async with link.card(options, services) as (transport, device):
            watcher = asyncio.ensure_future(server.watch(device)) if server is not None else None
            try:
                await self._serve_card(transport, device, options)
            finally:
                if watcher is not None:
                    watcher.cancel()

    async def _serve_card(self, transport: Any, device: Device, options: link.LinkOptions) -> None:
        failures = 0
        while self._active():
            if self._pairing_wanted:
                await self._run_pairing(device)
                continue
            saved = headphones.load(self.state_dir)
            if not saved:
                self._set("setup", "No headphones paired yet: tray menu > Pair new headphones")
                await self._pause(30)
                continue
            usable = [h for h in saved if not all(self._is_refused(m) for m in h.members)]
            if not usable:
                names = " and ".join(h.name for h in saved)
                self._set("setup", f"Pair {names} again (tray menu > Pair new headphones): they no longer "
                                   "accept this PC (reset, or paired with another device)")
                await self._pause(30)
                continue
            # The card stays loaded while something only the user can fix is
            # missing, so pairing still works meanwhile.
            problem = self._playback_problem()
            if problem:
                self._set("setup", problem)
                await self._pause(15)
                continue
            connections = await self._wait_for_earbuds(device, usable)
            if not connections:
                continue
            try:
                await self._stream(transport, device, connections, options)
                failures = 0
            except link.SetupError as error:  # the sound output, not the card
                self._set("setup", str(error))
                await self._pause(15)
            except (Exception, asyncio.CancelledError) as error:  # noqa: BLE001
                if isinstance(error, asyncio.CancelledError) and not unicast.cancelled_inside():
                    raise
                failures += 1
                logger.exception("stream failed")
                if failures >= 3:
                    raise  # restart the card
                self._set("error", f"Stream failed, trying again: {error!r}")
                await self._pause(2)
            finally:
                for connection in connections:
                    await link.disconnect_quietly(connection)

    async def _wait_for_earbuds(self, device: Device, saved: list[headphones.Headphones]) -> list[Connection]:
        """Connect the first saved headphones that show up (all their members,
        or as many as come within SECOND_EARBUD_S)."""
        assert self._stop is not None
        names = " or ".join(h.name for h in saved)
        self._set("waiting", f"Waiting for {names} (take them out of the case / switch them on)")
        connected: dict[str, Connection] = {}
        first_at: float | None = None
        chosen: headphones.Headphones | None = None
        while self._listening():
            candidates = chosen.members if chosen else [m for h in saved for m in h.members]
            for member in candidates:
                if member in connected or self._is_refused(member) or not self._listening():
                    continue
                if first_at is not None and time.monotonic() - first_at > SECOND_EARBUD_S:
                    break
                if self._wake is not None:
                    self._wake.clear()  # still listening: a request from before changed nothing here
                try:
                    connection = await link.connect_member(device, member, timeout=CONNECT_TRY_S,
                                                           interrupt=self._wake)
                except (core.TimeoutError, core.ConnectionError, asyncio.TimeoutError, link.PeerLeft):
                    continue  # still in the case / off / gone again
                except link.LostBond as error:
                    owner = next(h for h in saved if member in h.members)
                    logger.warning("%s: %s", owner.name, error)
                    self._refused[member] = time.monotonic() + REFUSED_RETRY_S
                    continue
                except core.ProtocolError as error:  # another refusal: try again next round
                    logger.warning("connecting %s failed: %r", member, error)
                    continue
                logger.info("connected %s", member)
                connected[member] = connection
                chosen = chosen or next(h for h in saved if member in h.members)
                self.current = chosen
                first_at = first_at or time.monotonic()
                self._set("connecting", f"{chosen.name}: connected {len(connected)} of {len(chosen.members)}")
                break  # look at the chosen set's other members next
            done = chosen is not None and all(m in connected or self._is_refused(m) for m in chosen.members)
            late = first_at is not None and time.monotonic() - first_at > SECOND_EARBUD_S
            if done or late:
                break
            if not any(not self._is_refused(m) for h in saved for m in h.members):
                break  # all of them refused our keys: _serve_card says so
        # One may have dropped again (back into the case) while we waited.
        alive = [c for c in connected.values() if c.handle in device.connections]
        if not self._listening():
            for connection in alive:
                await link.disconnect_quietly(connection)
            return []
        return alive

    async def _stream(
        self, transport: Any, device: Device, connections: list[Connection], options: link.LinkOptions
    ) -> None:
        assert self._stop is not None
        stop = asyncio.Event()
        self._session_stop = stop
        if not self._listening():
            stop.set()
        dropped: list[str] = []

        def on_disconnection(reason: int) -> None:
            dropped.append(str(reason))
            stop.set()  # an earbud went back into the case (or out of range)

        for connection in connections:
            connection.on(connection.EVENT_DISCONNECTION, on_disconnection)

        setting = options.setting
        rate = setting.sampling_frequency_hz
        try:
            source = capture.LoopbackCapture(self.config.device, rate)
        except RuntimeError as error:
            raise link.SetupError(str(error)) from error
        ring = capture.StereoRing(capacity_frames=rate)
        reader = capture.FrameReader(
            ring,
            rate * setting.frame_duration_us // 1_000_000,
            target_samples=int(self.audio_mode.buffer_ms * rate / 1000),
            hysteresis_samples=int(1.5 * rate / 1000),
        )
        args = types.SimpleNamespace(
            depth=self.audio_mode.depth, gain_db=0.0, seconds=0, stats_every=30.0,
            cis_grace_ms=self.config.cis_grace_ms, trace=False, keep_periods=20,
        )
        report: dict[str, Any] = {"started": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.last_session = report
        started = time.monotonic()
        self._set("connecting", "Starting the audio stream")
        try:
            async with link.streaming(device, connections, options, report, transport) as session:
                sides = " and ".join(e.side for e in session.earbuds)
                try:
                    source.start(ring)
                except RuntimeError as error:  # e.g. not 48000 Hz
                    raise link.SetupError(str(error)) from error
                self._streaming = True
                if self.config.auto_switch:
                    logger.info(self.switch.switch_to_output())
                    self._save()
                name = self.current.name if self.current else "headphones"
                earbuds = name if len(session.earbuds) > 1 else f"{name}, {sides} only (mono)"
                warning = audio_output.effects_warning(self.config.device)
                if warning:
                    logger.warning(warning)
                    self._set("streaming", f"Streaming to {earbuds}. Turn off Audio enhancements for "
                                           f"{self.config.device}: they add reverb")
                else:
                    self._set("streaming", f"Streaming to {earbuds}")
                await play.stream_live(session, reader, args, report, source, stop=stop)
        finally:
            self._streaming = False
            self._session_stop = None
            source.stop()
            if self.config.auto_switch or self.switch.saved:
                logger.info(self._restore_output())
            totals = report.get("totals", {})
            logger.info(
                "stream ended after %.0f s (%s): missed slots %s, underruns %s, dropped %s",
                time.monotonic() - started, "stopped" if self._stop.is_set() else "earbud left",
                totals.get("missed_slots"), totals.get("underruns"), dropped,
            )
