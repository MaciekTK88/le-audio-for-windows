"""Unicast LE Audio to headphones (BAP unicast client, audio source).

Flow per BAP 1.0.1 / ASCS 1.0:
  1. connect and encrypt both earbuds (stored bonds from leaudio-earbuds-info),
  2. Config Codec on one Sink ASE each (LC3, target latency "low latency"),
  3. LE Set CIG Parameters with one CIS per earbud, using the earbuds' QoS
     preferences from the Codec Configured state,
  4. Config QoS and Enable (Streaming Audio Contexts in the metadata),
  5. LE Create CIS for both, set up the host-to-controller ISO data path,
  6. wait for both ASEs to reach Streaming, then write one LC3 frame per SDU
     interval per CIS. Sending is paced by the controller's completed-packet
     reports (CisPacer), so it follows the radio clock, not Windows timers.
"""

from __future__ import annotations

import asyncio
import ctypes
import dataclasses
import logging
import sys
import time
from typing import Any

from bumble import gatt, hci
from bumble.device import CigParameters, CisLink, Connection, Device, Peer

from leaudio import le_audio
from leaudio.ascs_client import AseClient, streaming_contexts_metadata

logger = logging.getLogger(__name__)

CONTEXTS = {"media": 0x0004, "game": 0x0008, "unspecified": 0x0001}


def high_resolution_timers() -> None:
    """Ask Windows for 1 ms timer resolution (default is ~15.6 ms) while the
    card is open; end_high_resolution_timers() gives it back."""
    if sys.platform == "win32":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except OSError:
            logger.warning("timeBeginPeriod(1) failed")


def end_high_resolution_timers() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except OSError:
            logger.warning("timeEndPeriod(1) failed")


def _kernel32() -> Any:
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # HANDLEs are 64-bit: without these declarations ctypes passes a 32-bit
    # int and the calls fail (seen 2026-11-30).
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentThread.restype = wintypes.HANDLE
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetPriorityClass.restype = wintypes.BOOL
    kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    kernel32.GetPriorityClass.restype = wintypes.DWORD
    kernel32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    kernel32.SetThreadPriority.restype = wintypes.BOOL
    kernel32.GetThreadPriority.argtypes = [wintypes.HANDLE]
    kernel32.GetThreadPriority.restype = ctypes.c_int
    return kernel32


_before_hints: dict[str, Any] | None = None  # what realtime_hints() changed, for end_realtime_hints()


def realtime_hints() -> dict[str, Any]:
    """Make late reactions to the controller rarer while streaming.

    With queue depth 1 a completion handled more than ~5 ms late means a
    missed ISO event (2026-11-30). Raises the process to HIGH priority and the
    calling (asyncio) thread to HIGHEST, and keeps Python's garbage collector
    from pausing the loop: objects that exist after setup are frozen, and
    collections of new objects run less often. No admin rights needed.

    The tray streams many times in one process, so end_realtime_hints()
    undoes all of it when the stream ends: otherwise every stream froze the
    previous one's leftovers for good (frozen objects are never collected)
    and the app stayed at HIGH priority while idle.
    """
    global _before_hints
    import gc

    if _before_hints is not None:
        return {"gc": "already set"}
    done: dict[str, Any] = {}
    _before_hints = {"gc_threshold": gc.get_threshold()}
    gc.collect()  # garbage from before is not frozen with the rest
    gc.freeze()
    gc.set_threshold(50_000, 50, 100)
    done["gc"] = "frozen, threshold 50000"
    if sys.platform == "win32":
        kernel32 = _kernel32()
        _before_hints["priority_class"] = kernel32.GetPriorityClass(kernel32.GetCurrentProcess())
        _before_hints["thread_priority"] = kernel32.GetThreadPriority(kernel32.GetCurrentThread())
        high_priority_class, thread_priority_highest = 0x80, 2
        done["process_high"] = bool(
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), high_priority_class)
        )
        done["thread_highest"] = bool(
            kernel32.SetThreadPriority(kernel32.GetCurrentThread(), thread_priority_highest)
        )
        if not (done["process_high"] and done["thread_highest"]):
            done["error"] = ctypes.get_last_error()
    return done


def end_realtime_hints() -> None:
    """Undo realtime_hints(), from the same thread."""
    global _before_hints
    import gc

    before, _before_hints = _before_hints, None
    if before is None:
        return
    gc.unfreeze()
    gc.set_threshold(*before["gc_threshold"])
    if sys.platform == "win32" and "priority_class" in before:
        kernel32 = _kernel32()
        if before["priority_class"]:
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), before["priority_class"])
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), before["thread_priority"])


LEFT, RIGHT = 0x1, 0x2  # Audio Location bits: front left, front right


@dataclasses.dataclass(frozen=True)
class StreamPlan:
    ase_id: int
    allocation: int  # Audio_Channel_Allocation; 0 = mono
    channels: int  # LC3 frames per SDU, one per channel


def plan_streams(locations: int, channel_counts: list[int], sink_ase_ids: list[int]) -> list[StreamPlan]:
    """How to feed one connected device (BAP lets a stereo device take both
    channels in one SDU, or one channel per ASE, each on its own CIS)."""
    first = sink_ase_ids[0]
    lr = locations & (LEFT | RIGHT)
    if lr == LEFT | RIGHT:  # a headset (or an earbud that can play either side)
        if 2 in channel_counts:
            return [StreamPlan(first, LEFT | RIGHT, 2)]
        if len(sink_ase_ids) >= 2:
            return [StreamPlan(first, LEFT, 1), StreamPlan(sink_ase_ids[1], RIGHT, 1)]
        return [StreamPlan(first, 0, 1)]  # one channel only: a mono mix
    if lr:  # one earbud of a set (the AZ100: left or right)
        return [StreamPlan(first, lr, 1)]
    return [StreamPlan(first, 0, 1)]  # no left/right location: mono


@dataclasses.dataclass
class Earbud:
    """One stream endpoint (ASE) on a connected device: an earbud of a set,
    a headset's stereo ASE, or one of a headset's two ASEs."""

    connection: Connection
    peer: Peer
    ase: AseClient
    sink_ase_id: int
    allocation: int
    codec_configured: dict[str, Any] = dataclasses.field(default_factory=dict)
    cis_id: int = 0
    cis_handle: int = 0
    cis_link: CisLink | None = None
    channels: int = 1

    @property
    def sides(self) -> list[str]:
        """The audio of each LC3 frame in an SDU, in allocation order."""
        if self.channels == 2 and self.allocation & (LEFT | RIGHT) == LEFT | RIGHT:
            return ["left", "right"]
        if self.allocation & LEFT:
            return ["left"]
        if self.allocation & RIGHT:
            return ["right"]
        return ["mono"]

    @property
    def side(self) -> str:
        return "+".join(self.sides)

    @property
    def address(self) -> str:
        return str(self.connection.peer_address)


@dataclasses.dataclass
class SessionParameters:
    setting: le_audio.Lc3Setting
    presentation_delay_us: int
    retransmission_number: int
    max_transport_latency_ms: int
    contexts: int
    cig_id: int = 1


@dataclasses.dataclass
class Session:
    device: Device
    earbuds: list[Earbud]
    parameters: SessionParameters
    transport: Any = None  # set by link.earbuds_session (used by leaudio-play --trace)

    def describe(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "setting": dataclasses.asdict(self.parameters.setting),
            "presentation_delay_us": self.parameters.presentation_delay_us,
            "retransmission_number": self.parameters.retransmission_number,
            "max_transport_latency_ms": self.parameters.max_transport_latency_ms,
            "contexts": f"0x{self.parameters.contexts:04x}",
            "earbuds": [],
        }
        for earbud in self.earbuds:
            link = earbud.cis_link
            entry: dict[str, Any] = {
                "address": earbud.address,
                "side": earbud.side,
                "sink_ase_id": earbud.sink_ase_id,
                "cis_id": earbud.cis_id,
                "cis_handle": earbud.cis_handle,
                "codec_configured": earbud.codec_configured,
                "channels": earbud.channels,
            }
            if link is not None:
                entry["cis"] = {
                    "transport_latency_c_to_p_us": link.transport_latency_c_to_p,
                    "cig_sync_delay_us": link.cig_sync_delay,
                    "cis_sync_delay_us": link.cis_sync_delay,
                    "iso_interval_ms": link.iso_interval,
                    "nse": link.nse,
                    "bn_c_to_p": link.bn_c_to_p,
                    "ft_c_to_p": link.ft_c_to_p,
                    "max_pdu_c_to_p": link.max_pdu_c_to_p,
                    "phy_c_to_p": str(link.phy_c_to_p),
                }
            result["earbuds"].append(entry)
        return result


async def prepare_earbud(connection: Connection) -> tuple[Peer, AseClient, int, list[int]]:
    """GATT discovery, Sink Audio Locations, the LC3 sink channel counts and
    ASE subscriptions for one device."""
    peer = Peer(connection)
    try:
        await asyncio.wait_for(peer.request_mtu(247), 10)
    except Exception as error:  # noqa: BLE001 - MTU exchange is optional
        logger.warning("MTU exchange failed: %r", error)
    await asyncio.wait_for(peer.discover_services(), 20)
    for service in peer.services:
        await asyncio.wait_for(service.discover_characteristics(), 20)
    locations = 0
    channel_counts: set[int] = set()
    for service in peer.get_services_by_uuid(gatt.GATT_PUBLISHED_AUDIO_CAPABILITIES_SERVICE):
        if chars := service.get_characteristics_by_uuid(
            gatt.GATT_SINK_AUDIO_LOCATION_CHARACTERISTIC
        ):
            value = bytes(await asyncio.wait_for(chars[0].read_value(), 10))
            locations |= int.from_bytes(value[:4], "little")
        for char in service.get_characteristics_by_uuid(gatt.GATT_SINK_PAC_CHARACTERISTIC):
            raw = bytes(await asyncio.wait_for(char.read_value(), 10))
            for record in le_audio.pac_records(raw):
                if record.get("codec") == "LC3":
                    channel_counts.update(record.get("capabilities", {}).get("channel_counts", [1]))
    ase = AseClient(peer)
    await ase.start()
    if not ase.sink_ase_ids:
        raise LookupError(f"{connection.peer_address} has no Sink ASE")
    return peer, ase, locations, sorted(channel_counts) or [1]


async def open_session(
    device: Device,
    connections: list[Connection],
    setting: le_audio.Lc3Setting,
    contexts: int = CONTEXTS["media"],
    presentation_delay_us: int | None = None,
    retransmission_number: int | None = None,
    max_transport_latency_ms: int | None = None,
    cig_id: int = 1,
    ccids: tuple[int, ...] = (),
) -> Session:
    """Configure and start the sink streams of the (connected, encrypted) devices:
    one per earbud of a set, one or two per headset (plan_streams)."""
    found = [(connection, *await prepare_earbud(connection)) for connection in connections]
    earbuds: list[Earbud] = []
    try:
        return await _start_streams(device, found, earbuds, setting, contexts, presentation_delay_us,
                                    retransmission_number, max_transport_latency_ms, cig_id, ccids)
    except BaseException:
        # A Session never came out of this, so link.streaming() cannot close
        # it: release the ASEs configured so far, drop the CISes and the CIG.
        partial = Session(device, earbuds, SessionParameters(setting, 0, 0, 0, contexts, cig_id))
        problems = await close_session(partial)
        logger.info("cleaned up a half-built stream (%s)", "; ".join(problems) or "no problems")
        raise


async def _start_streams(
    device: Device,
    found: list[tuple[Connection, Peer, AseClient, int, list[int]]],
    earbuds: list[Earbud],
    setting: le_audio.Lc3Setting,
    contexts: int,
    presentation_delay_us: int | None,
    retransmission_number: int | None,
    max_transport_latency_ms: int | None,
    cig_id: int,
    ccids: tuple[int, ...],
) -> Session:
    """open_session after GATT discovery; adds to `earbuds` as it goes."""
    # Two earbuds that each claim both sides and take one channel: split them.
    split = len(found) == 2 and all(f[3] & (LEFT | RIGHT) == LEFT | RIGHT and 2 not in f[4] for f in found)
    for index, (connection, peer, ase, locations, channel_counts) in enumerate(found):
        plans = ([StreamPlan(ase.sink_ase_ids[0], (LEFT, RIGHT)[index], 1)] if split
                 else plan_streams(locations, channel_counts, ase.sink_ase_ids))
        for plan in plans:
            earbud = Earbud(connection, peer, ase, plan.ase_id, plan.allocation, channels=plan.channels)
            result = await ase.config_codec(earbud.sink_ase_id, setting, plan.allocation)
            if result.get("response") != "success":
                raise RuntimeError(f"Config Codec on {earbud.address} failed: {result}")
            earbud.codec_configured = result["state"]
            earbuds.append(earbud)
    earbuds.sort(key=lambda e: (e.allocation & -e.allocation) or 0xFFFFFFFF)  # left first

    prefs = [e.codec_configured for e in earbuds]
    parameters = SessionParameters(
        setting=setting,
        presentation_delay_us=(
            presentation_delay_us
            if presentation_delay_us is not None
            else max(p.get("presentation_delay_min_us", 0) for p in prefs)
        ),
        retransmission_number=(
            retransmission_number
            if retransmission_number is not None
            else max(p.get("preferred_retransmission_number", 2) for p in prefs)
        ),
        max_transport_latency_ms=(
            max_transport_latency_ms
            if max_transport_latency_ms is not None
            else max(p.get("max_transport_latency_ms", 10) for p in prefs)
        ),
        contexts=contexts,
        cig_id=cig_id,
    )
    for index, earbud in enumerate(earbuds):
        earbud.cis_id = index + 1

    cis_handles = await device.setup_cig(
        CigParameters(
            cig_id=cig_id,
            cis_parameters=[
                CigParameters.CisParameters(
                    cis_id=earbud.cis_id,
                    max_sdu_c_to_p=setting.octets_per_codec_frame * earbud.channels,
                    max_sdu_p_to_c=0,
                    phy_c_to_p=hci.PhyBit.LE_2M,
                    phy_p_to_c=hci.PhyBit.LE_2M,
                    rtn_c_to_p=parameters.retransmission_number,
                    rtn_p_to_c=0,
                )
                for earbud in earbuds
            ],
            sdu_interval_c_to_p=setting.frame_duration_us,
            sdu_interval_p_to_c=setting.frame_duration_us,
            framing=CigParameters.Framing.UNFRAMED,
            max_transport_latency_c_to_p=parameters.max_transport_latency_ms,
            max_transport_latency_p_to_c=parameters.max_transport_latency_ms,
        )
    )
    for earbud, handle in zip(earbuds, cis_handles):
        earbud.cis_handle = handle

    for earbud in earbuds:
        result = await earbud.ase.config_qos(
            earbud.sink_ase_id,
            cig_id=cig_id,
            cis_id=earbud.cis_id,
            sdu_interval_us=setting.frame_duration_us,
            max_sdu=setting.octets_per_codec_frame * earbud.channels,
            retransmission_number=parameters.retransmission_number,
            max_transport_latency_ms=parameters.max_transport_latency_ms,
            presentation_delay_us=parameters.presentation_delay_us,
        )
        if result.get("response") != "success":
            raise RuntimeError(f"Config QoS on {earbud.address} failed: {result}")

    metadata = streaming_contexts_metadata(contexts, ccids)
    for earbud in earbuds:
        result = await earbud.ase.enable(earbud.sink_ase_id, metadata)
        if result.get("response") != "success":
            raise RuntimeError(f"Enable on {earbud.address} failed: {result}")

    links = await asyncio.wait_for(
        device.create_cis([(e.cis_handle, e.connection) for e in earbuds]), 20
    )
    for earbud, link in zip(earbuds, links):
        earbud.cis_link = link
        await link.setup_data_path(CisLink.Direction.HOST_TO_CONTROLLER)
    for earbud in earbuds:
        await earbud.ase.wait_state(earbud.sink_ase_id, "STREAMING", timeout=5)
    return Session(device, earbuds, parameters)


def cancelled_inside() -> bool:
    """True if a CancelledError came from a future cancelled under us (Bumble
    cancels the pending GATT requests of a connection that drops), not from
    our own task being cancelled (Ctrl+C, quit)."""
    task = asyncio.current_task()
    return task is not None and not task.cancelling()


async def close_session(session: Session) -> list[str]:
    """Disable and release the ASEs, drop the CISes and the CIG. Never raises."""
    problems: list[str] = []
    # An earbud put back into the case is gone already: asking it to disable
    # and release only waits for timeouts (20 s, seen 2026-11-30).
    connected = [e for e in session.earbuds if e.connection.handle in session.device.connections]
    for earbud in connected:
        for step in ("disable", "release"):
            try:
                await asyncio.wait_for(getattr(earbud.ase, step)(earbud.sink_ase_id), 5)
            except asyncio.CancelledError as error:
                if not cancelled_inside():
                    raise
                problems.append(f"{earbud.side} {step}: {error!r} (earbud left)")
            except Exception as error:  # noqa: BLE001
                problems.append(f"{earbud.side} {step}: {error!r}")
    for earbud in connected:
        # A CIS that is already gone (Bumble drops it from cis_links) only
        # waited 5 s for the controller to refuse its disconnection.
        if earbud.cis_link is not None and earbud.cis_link.handle in session.device.cis_links:
            try:
                await asyncio.wait_for(earbud.cis_link.disconnect(), 5)
            except asyncio.CancelledError as error:
                if not cancelled_inside():
                    raise
                problems.append(f"{earbud.side} CIS disconnect: {error!r} (earbud left)")
            except Exception as error:  # noqa: BLE001
                problems.append(f"{earbud.side} CIS disconnect: {error!r}")
    try:
        await session.device.send_sync_command(
            hci.HCI_LE_Remove_CIG_Command(cig_id=session.parameters.cig_id)
        )
    except Exception as error:  # noqa: BLE001
        problems.append(f"remove CIG: {error!r}")
    return problems


class CisPacer:
    """Keeps at most `depth` SDUs for one CIS between Bumble and the radio.

    The controller reports each SDU as completed once it has been sent (or
    flushed), one per ISO interval, so writing a new SDU on each completion
    follows the radio clock. If no completion comes within `stall_timeout`,
    the write goes ahead anyway and is counted as a stall.
    """

    def __init__(self, link: CisLink, depth: int, stall_timeout: float) -> None:
        queue = link.data_packet_queue
        if queue is None:
            raise ValueError("CIS has no data packet queue")
        self.link = link
        self.queue = queue
        self.depth = depth
        self.stall_timeout = stall_timeout
        self.stalls = 0
        self._flow = asyncio.Event()
        queue.on("flow", self._flow.set)

    def pending(self) -> int:
        """SDUs for this CIS waiting in Bumble's queue or in the controller."""
        state = self.queue._connection_state.get(self.link.handle)  # noqa: SLF001
        in_flight = state.in_flight if state is not None else 0
        waiting = sum(1 for _, handle in self.queue._packets if handle == self.link.handle)  # noqa: SLF001
        return in_flight + waiting

    async def wait_room(self) -> None:
        """Return once fewer than `depth` SDUs are pending (or after a stall)."""
        while self.pending() >= self.depth:
            self._flow.clear()
            try:
                await asyncio.wait_for(self._flow.wait(), self.stall_timeout)
            except asyncio.TimeoutError:
                self.stalls += 1
                break

    def send(self, sdu: bytes) -> None:
        self.link.write(sdu)

    async def write(self, sdu: bytes) -> None:
        await self.wait_room()
        self.send(sdu)


class CigPacer:
    """Waits until every CIS of the CIG has room for its next SDU.

    The completions of both CIS normally arrive together. When an earbud does
    not acknowledge an SDU, the AX211 reports that one completion ~11 ms late
    while the other CIS's arrives on time (2026-11-30: send gaps match
    Tx_UnACKed_Packets one to one). At queue depth 1, waiting for it made the
    next SDU miss its ISO event as well. So once one CIS has room, the others
    get `grace_s`; then the SDU goes out anyway, at most one over their depth.
    Without `grace_s` this is the same as waiting on each CisPacer in turn.
    """

    def __init__(self, pacers: list[CisPacer], stall_timeout: float,
                 grace_s: float | None = None, clock: Any = time.perf_counter) -> None:
        self.pacers = pacers
        self.stall_timeout = stall_timeout
        self.grace_s = grace_s
        self.clock = clock
        self.stalls = 0
        self.late_sends = [0 for _ in pacers]  # sent before this CIS's completion came
        self._flow = asyncio.Event()
        queues = {id(p.queue): p.queue for p in pacers}  # Bumble shares one ISO queue
        for queue in queues.values():
            queue.on("flow", self._flow.set)

    async def wait_room(self) -> None:
        first_room: float | None = None
        while True:
            pending = [p.pending() for p in self.pacers]
            waiting = [i for i, p in enumerate(self.pacers) if pending[i] >= p.depth]
            if not waiting:
                return
            grace = (self.grace_s is not None and len(waiting) < len(self.pacers)
                     and all(pending[i] <= self.pacers[i].depth for i in waiting))
            timeout = self.stall_timeout
            if grace:
                now = self.clock()
                if first_room is None:
                    first_room = now
                timeout = first_room + self.grace_s - now
                if timeout <= 0:
                    for i in waiting:
                        self.late_sends[i] += 1
                    return
            self._flow.clear()
            try:
                await asyncio.wait_for(self._flow.wait(), timeout)
            except asyncio.TimeoutError:
                if not grace:
                    self.stalls += 1
                    return


# Bumble c58b8f6 has the opcode but no command class for LE Read ISO Link
# Quality (Core 5.4, Vol 4, Part E, 7.8.116). The class name maps to the opcode.
@dataclasses.dataclass
class HCI_LE_Read_ISO_Link_Quality_ReturnParameters(hci.HCI_StatusReturnParameters):
    connection_handle: int = hci.field(metadata=hci.metadata(2))
    tx_unacked_packets: int = hci.field(metadata=hci.metadata(4))
    tx_flushed_packets: int = hci.field(metadata=hci.metadata(4))
    tx_last_subevent_packets: int = hci.field(metadata=hci.metadata(4))
    retransmitted_packets: int = hci.field(metadata=hci.metadata(4))
    crc_error_packets: int = hci.field(metadata=hci.metadata(4))
    rx_unreceived_packets: int = hci.field(metadata=hci.metadata(4))
    duplicate_packets: int = hci.field(metadata=hci.metadata(4))


@hci.HCI_SyncCommand.sync_command(HCI_LE_Read_ISO_Link_Quality_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_ISO_Link_Quality_Command(
    hci.HCI_SyncCommand[HCI_LE_Read_ISO_Link_Quality_ReturnParameters]
):
    connection_handle: int = dataclasses.field(metadata=hci.metadata(2))


# Bumble c58b8f6 reads Time_Offset as 4 bytes; Core 5.4 (Vol 4, Part E,
# 7.8.96) and the AX211 send 3, so its parser fails. Registering this class
# replaces Bumble's for the opcode.
@dataclasses.dataclass
class HCI_LE_Read_ISO_TX_Sync_ReturnParameters(hci.HCI_StatusReturnParameters):
    connection_handle: int = hci.field(metadata=hci.metadata(2))
    packet_sequence_number: int = hci.field(metadata=hci.metadata(2))
    tx_time_stamp: int = hci.field(metadata=hci.metadata(4))
    time_offset: int = hci.field(metadata=hci.metadata(3))


@hci.HCI_SyncCommand.sync_command(HCI_LE_Read_ISO_TX_Sync_ReturnParameters)
@dataclasses.dataclass
class HCI_LE_Read_ISO_TX_Sync_Command(hci.HCI_SyncCommand[HCI_LE_Read_ISO_TX_Sync_ReturnParameters]):
    connection_handle: int = dataclasses.field(metadata=hci.metadata(2))


async def read_tx_sync(device: Device, handle: int) -> tuple[int, int] | None:
    """(sequence number, CIG time stamp in us) of the last SDU sent on a CIS."""
    try:
        response = await device.send_sync_command(HCI_LE_Read_ISO_TX_Sync_Command(connection_handle=handle))
    except Exception as error:  # noqa: BLE001 - nothing sent yet, or not supported
        logger.debug("LE Read ISO TX Sync failed: %r", error)
        return None
    return response.packet_sequence_number, response.tx_time_stamp


def stream_offset_us(a: tuple[int, int], b: tuple[int, int], interval_us: int,
                     a_skipped: int = 0, b_skipped: int = 0) -> int:
    """How much later CIS `a` sends each audio frame than CIS `b`, in us.

    Both CIS get frame n as their n-th SDU (minus the frames skipped on
    purpose), so frame n's event time is time_stamp - (seq + skipped) *
    interval on each. 0 when the earbuds play in step; +interval when `a`
    has one SDU too many queued and plays every frame one ISO interval late
    (an echo between the ears, heard as reverb on 2026-11-30).
    """
    seq = ((a[0] + a_skipped) - (b[0] + b_skipped) + 0x8000) % 0x10000 - 0x8000
    stamp = (a[1] - b[1] + 0x80000000) % 0x100000000 - 0x80000000
    return stamp - seq * interval_us


LINK_QUALITY_FIELDS = (
    "tx_unacked_packets",
    "tx_flushed_packets",
    "tx_last_subevent_packets",
    "retransmitted_packets",
    "crc_error_packets",
    "rx_unreceived_packets",
    "duplicate_packets",
)


async def read_link_quality(device: Device, handle: int) -> dict[str, Any]:
    """Counters since the CIS was created. `tx_flushed_packets` are SDUs that
    never reached the earbud in time (audible as dropouts)."""
    try:
        r = await device.send_sync_command(
            HCI_LE_Read_ISO_Link_Quality_Command(connection_handle=handle)
        )
    except Exception as error:  # noqa: BLE001
        return {"error": repr(error)}
    return {name: getattr(r, name) for name in LINK_QUALITY_FIELDS}


def interval_stats(times: list[float], nominal_ms: float | None = None) -> dict[str, float]:
    """Statistics of the gaps between consecutive timestamps, in ms.

    With `nominal_ms` (the SDU interval), also counts gaps longer than 2 and 3
    intervals: with a queue depth of 2, a gap over 2 intervals may leave the
    controller without an SDU (a dropout the link-quality counters do not show).
    """
    gaps = [(b - a) * 1000 for a, b in zip(times, times[1:])]
    if not gaps:
        return {}
    ordered = sorted(gaps)
    mean = sum(gaps) / len(gaps)
    stats = {
        "count": len(gaps),
        "mean_ms": round(mean, 3),
        "stdev_ms": round((sum((g - mean) ** 2 for g in gaps) / len(gaps)) ** 0.5, 3),
        "p99_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))], 3),
        "max_ms": round(ordered[-1], 3),
        "min_ms": round(ordered[0], 3),
    }
    if nominal_ms:
        stats["over_2x"] = sum(1 for g in gaps if g > 2 * nominal_ms)
        stats["over_3x"] = sum(1 for g in gaps if g > 3 * nominal_ms)
    return stats


def now() -> float:
    return time.perf_counter()
