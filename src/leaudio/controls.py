"""Earbud buttons control Windows media (LE Audio Media Control Profile).

LE Audio earbuds send play/pause/next/previous to the device they stream
from, through that device's Generic Media Control Service (GMCS), and look
at its Media State to decide between play and pause. We serve GMCS (Bumble's
`GenericMediaControlService` is a test stub, so the values and the control
point are filled in here) and pass the commands to the current Windows media
session (Spotify, browsers, ...) through WinRT's media transport controls,
the API behind Windows' own media flyout. That needs no input injection;
without the WinRT packages, media keys are sent instead. The stream's Enable
metadata names our GMCS by its Content Control ID (CCID), as phones do.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from bumble import gatt
from bumble.device import Connection, Device
from bumble.profiles import mcp

logger = logging.getLogger(__name__)

CCID = 0x01
SUPPORTED = (
    mcp.MediaControlPointOpcodeSupported.PLAY
    | mcp.MediaControlPointOpcodeSupported.PAUSE
    | mcp.MediaControlPointOpcodeSupported.STOP
    | mcp.MediaControlPointOpcodeSupported.PREVIOUS_TRACK
    | mcp.MediaControlPointOpcodeSupported.NEXT_TRACK
)
Op = mcp.MediaControlPointOpcode
RESULT_SUCCESS = 0x01
RESULT_NOT_SUPPORTED = 0x02
RESULT_INACTIVE = 0x03

VK = {Op.PLAY: 0xB3, Op.PAUSE: 0xB3, Op.STOP: 0xB2, Op.NEXT_TRACK: 0xB0, Op.PREVIOUS_TRACK: 0xB1}


class WindowsMedia:
    """The current Windows media session."""

    def __init__(self) -> None:
        self._manager: Any = None
        self._winrt = True

    async def _session(self) -> Any:
        if not self._winrt:
            return None
        try:
            if self._manager is None:
                from winrt.windows.media.control import (
                    GlobalSystemMediaTransportControlsSessionManager as Manager,
                )

                self._manager = await Manager.request_async()
            return self._manager.get_current_session()
        except Exception as error:  # noqa: BLE001 - no WinRT: media keys
            logger.info("WinRT media control unavailable (%r): using media keys", error)
            self._winrt = False
            return None

    async def state(self) -> mcp.MediaState:
        session = await self._session()
        if session is None:
            return mcp.MediaState.INACTIVE if self._winrt else mcp.MediaState.PAUSED
        status = int(session.get_playback_info().playback_status)  # 4 playing, 5 paused
        return {4: mcp.MediaState.PLAYING, 5: mcp.MediaState.PAUSED}.get(status, mcp.MediaState.PAUSED)

    async def command(self, opcode: int) -> int:
        """Run an MCP opcode on Windows; returns an MCP result code."""
        if opcode not in VK:
            return RESULT_NOT_SUPPORTED
        session = await self._session()
        if session is None:
            if self._winrt:
                return RESULT_INACTIVE
            press_media_key(VK[opcode])
            return RESULT_SUCCESS
        calls = {
            Op.PLAY: session.try_play_async, Op.PAUSE: session.try_pause_async,
            Op.STOP: session.try_stop_async, Op.NEXT_TRACK: session.try_skip_next_async,
            Op.PREVIOUS_TRACK: session.try_skip_previous_async,
        }
        try:
            done = await calls[opcode]()
        except Exception as error:  # noqa: BLE001
            logger.warning("media command %s failed: %r", Op(opcode).name, error)
            return RESULT_INACTIVE
        return RESULT_SUCCESS if done else RESULT_INACTIVE


def press_media_key(vk: int) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0x1, 0)  # KEYEVENTF_EXTENDEDKEY
    user32.keybd_event(vk, 0, 0x1 | 0x2, 0)  # ... | KEYEVENTF_KEYUP


class MediaControlServer(mcp.GenericMediaControlService):
    """GMCS as the earbuds see it: Windows' media session behind it."""

    def __init__(self, media: WindowsMedia | None = None, name: str = "Windows") -> None:
        super().__init__(media_player_name=name)
        self.media = media or WindowsMedia()
        self.state = mcp.MediaState.PAUSED
        self.media_state_characteristic.value = bytes([self.state])
        self.media_control_point_opcodes_supported_characteristic.value = int(SUPPORTED).to_bytes(4, "little")
        self.content_control_id_characteristic.value = bytes([CCID])
        self.track_title_characteristic.value = b""
        self.track_duration_characteristic.value = (-1).to_bytes(4, "little", signed=True)  # unknown
        self.track_position_characteristic.value = (-1).to_bytes(4, "little", signed=True)
        self.device: Device | None = None
        self.commands: list[str] = []  # for the log and the tests
        self.settle_s = 0.3  # the player's time to change state before we read it
        self.pending: set[asyncio.Future[None]] = set()
        self._order = asyncio.Lock()

    async def on_media_control_point(self, connection: Connection, data: bytes) -> None:
        """The earbud wrote the control point. Bumble sends the ATT Write
        Response only when this returns, so it returns at once: the command,
        its result notification (MCS: after the response) and the new Media
        State follow in a task. Awaited here, a slow or failing player held
        the response back, and a failure sent none at all, after which the
        earbud may make no ATT request on that link for good."""
        if data:
            task = asyncio.ensure_future(self._run_command(connection, data[0]))
            self.pending.add(task)
            task.add_done_callback(self.pending.discard)

    async def _run_command(self, connection: Connection, opcode: int) -> None:
        async with self._order:  # two quick presses run in the order they came
            try:
                result = await self.media.command(opcode)
                name = Op(opcode).name if opcode in Op.__members__.values() else f"0x{opcode:02x}"
                self.commands.append(name)
                logger.info("earbud button: %s -> %s", name,
                            {1: "done", 2: "not supported", 3: "no player"}.get(result))
                await connection.device.notify_subscriber(
                    connection, self.media_control_point_characteristic, value=bytes([opcode, result])
                )
                await asyncio.sleep(self.settle_s)  # let the player change state, then tell the earbuds
                await self.refresh()
            except Exception as error:  # noqa: BLE001 - the next press or refresh tries again
                logger.warning("media command 0x%02x failed: %r", opcode, error)

    async def refresh(self) -> None:
        state = await self.media.state()
        if state != self.state:
            self.state = state
            self.media_state_characteristic.value = bytes([state])
            if self.device is not None:
                await self.device.notify_subscribers(self.media_state_characteristic)

    async def watch(self, device: Device, every_s: float = 1.0) -> None:
        """Keep Media State current (the earbuds pick play or pause from it)."""
        self.device = device
        while True:
            try:
                await self.refresh()
            except Exception as error:  # noqa: BLE001 - next round
                logger.debug("media state refresh failed: %r", error)
            await asyncio.sleep(every_s)


def gatt_services(server: MediaControlServer) -> list[gatt.Service]:
    """What to add to our GATT server. Bumble's Device already serves the
    Generic Attribute service with Service Changed and Database Hash, so
    earbuds that cached our database before can see that it changed."""
    return [server]
