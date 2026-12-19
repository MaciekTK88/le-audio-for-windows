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

from bumble import core, gatt, hci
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
    calling (asyncio) thread to HIGHEST and makes it an MMCSS "Pro Audio"
    thread (mmcss_begin, 2026-12-09), and keeps Python's garbage collector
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
        _before_hints["mmcss"] = mmcss_begin()
        done["mmcss"] = _before_hints["mmcss"] is not None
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
    mmcss_end(before.get("mmcss"))
    if sys.platform == "win32" and "priority_class" in before:
        kernel32 = _kernel32()
        if before["priority_class"]:
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), before["priority_class"])
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), before["thread_priority"])


AVRT_PRIORITY_HIGH = 1


def _avrt() -> Any:
    from ctypes import wintypes

    avrt = ctypes.WinDLL("avrt", use_last_error=True)
    avrt.AvSetMmThreadCharacteristicsW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    avrt.AvSetMmThreadCharacteristicsW.restype = wintypes.HANDLE
    avrt.AvSetMmThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    avrt.AvSetMmThreadPriority.restype = wintypes.BOOL
    avrt.AvRevertMmThreadCharacteristics.argtypes = [wintypes.HANDLE]
    avrt.AvRevertMmThreadCharacteristics.restype = wintypes.BOOL
    return avrt


def mmcss_begin() -> int | None:
    """Make the calling thread an MMCSS "Pro Audio" thread, as Windows' own
    audio engine does; mmcss_end(handle), from the same thread, undoes it.

    A HIGH process's threads reach priority 15 at most, the top of the range
    normal programs share (their threads reach it too, with Windows' dynamic
    boosts). MMCSS threads run at 24-26 (measured 2026-12-09: 25 with
    AVRT_PRIORITY_HIGH), above every program that is not itself real-time
    audio, like the audio engine that plays a video's sound. No admin rights
    needed. None where it is not available."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    try:
        avrt = _avrt()
        task = wintypes.DWORD(0)
        handle = avrt.AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(task))
    except OSError as error:
        logger.debug("MMCSS not available: %r", error)
        return None
    if not handle:
        logger.debug("MMCSS registration failed: error %d", ctypes.get_last_error())
        return None
    avrt.AvSetMmThreadPriority(handle, AVRT_PRIORITY_HIGH)
    return handle


def mmcss_end(handle: int | None) -> None:
    if handle:
        try:
            _avrt().AvRevertMmThreadCharacteristics(handle)
        except OSError as error:
            logger.debug("MMCSS revert failed: %r", error)


class UsbThreadBoost:
    """Bumble's USB event thread as an MMCSS thread while streaming.

    Every completion, the clock the stream follows, reaches the asyncio loop
    through that thread (python-libusb1 callbacks). MMCSS registration works
    only from inside the thread, so a wrapper around its libusb event call,
    which Bumble's loop looks up on every pass, does it there: on the thread's
    next event after start(), and back after stop() (which wakes the thread).
    The wrapper stays for the card session (two attribute reads per pass), so
    there is one boost per transport: use UsbThreadBoost.of(transport).
    Does nothing for a transport without a libusb context (or not on Windows).
    """

    def __init__(self, context: Any) -> None:
        self.context = context
        self.wanted = False
        self.handle: int | None = None
        self.registered = 0  # times the thread took MMCSS (for the report)
        if context is not None:
            original = context.handleEvents  # the class's, bound

            def handle_events() -> Any:
                if self.wanted and self.handle is None:
                    self.handle = mmcss_begin()
                    self.registered += self.handle is not None
                elif not self.wanted and self.handle is not None:
                    mmcss_end(self.handle)
                    self.handle = None
                return original()

            context.handleEvents = handle_events

    @classmethod
    def of(cls, transport: Any) -> UsbThreadBoost:
        context = getattr(transport, "context", None) if sys.platform == "win32" else None
        if context is None:
            return cls(None)
        boost = getattr(context, "_leaudio_boost", None)
        if boost is None:
            boost = cls(context)
            context._leaudio_boost = boost
        return boost

    def start(self) -> None:
        if self.context is not None:
            self.wanted = True

    def stop(self) -> None:
        if self.context is None:
            return
        self.wanted = False
        try:
            self.context.interruptEventHandler()
        except Exception as error:  # noqa: BLE001 - it reverts on its next event then
            logger.debug("could not wake the USB event thread: %r", error)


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


# The earbuds answer the MTU request within tens of ms. No answer at all
# means the link is unusable for GATT (an ATT bearer is dead after a timeout).
MTU_TIMEOUT_S = 5.0


class NoAnswer(Exception):
    """A connected earbud did not answer the first GATT request."""


class UnsupportedHeadphones(Exception):
    """The headphones take nothing this app can send (no shared LC3 setting)."""


@dataclasses.dataclass
class SinkInfo:
    """What one device's PACS says about its audio output."""

    locations: int = 0  # Sink Audio Locations bits
    lc3_records: list[dict[str, Any]] = dataclasses.field(default_factory=list)  # Sink PAC, LC3 only
    available_contexts: int | None = None  # sink half of Available Audio Contexts; None: not read

    @property
    def channel_counts(self) -> list[int]:
        counts = {n for r in self.lc3_records for n in r.get("capabilities", {}).get("channel_counts", [1])}
        return sorted(counts) or [1]


async def prepare_earbud(connection: Connection) -> tuple[Peer, AseClient, SinkInfo]:
    """GATT discovery, Sink Audio Locations, the LC3 Sink PAC records,
    Available Audio Contexts and ASE subscriptions for one device."""
    peer = Peer(connection)
    try:
        await asyncio.wait_for(peer.request_mtu(247), MTU_TIMEOUT_S)
    except (TimeoutError, core.TimeoutError) as error:
        # 2026-12-10: each time after an earbud's connection had failed with
        # "HCI_DISCONNECT_COMMAND failed (UNKNOWN_CONNECTION_IDENTIFIER_ERROR)"
        # (6 of 6 in the tray log), the answers came back but Bumble got them
        # as "unexpected response, there is no pending request", and the setup
        # waited 10 s here and 20 s for discovery.
        raise NoAnswer(
            f"{connection.peer_address} did not answer the MTU request within {MTU_TIMEOUT_S:g} s"
        ) from error
    except Exception as error:  # noqa: BLE001 - MTU exchange is optional
        logger.warning("MTU exchange failed: %r", error)
    await asyncio.wait_for(peer.discover_services(), 20)
    for service in peer.services:
        await asyncio.wait_for(service.discover_characteristics(), 20)
    info = SinkInfo()
    for service in peer.get_services_by_uuid(gatt.GATT_PUBLISHED_AUDIO_CAPABILITIES_SERVICE):
        if chars := service.get_characteristics_by_uuid(
            gatt.GATT_SINK_AUDIO_LOCATION_CHARACTERISTIC
        ):
            value = bytes(await asyncio.wait_for(chars[0].read_value(), 10))
            info.locations |= int.from_bytes(value[:4], "little")
        for char in service.get_characteristics_by_uuid(gatt.GATT_SINK_PAC_CHARACTERISTIC):
            raw = bytes(await asyncio.wait_for(char.read_value(), 10))
            info.lc3_records += [r for r in le_audio.pac_records(raw) if r.get("codec") == "LC3"]
        if chars := service.get_characteristics_by_uuid(
            gatt.GATT_AVAILABLE_AUDIO_CONTEXTS_CHARACTERISTIC
        ):
            try:
                value = bytes(await asyncio.wait_for(chars[0].read_value(), 10))
            except Exception as error:  # noqa: BLE001 - only used to pick the context
                logger.warning("%s: reading Available Audio Contexts failed: %r", connection.peer_address, error)
            else:
                if len(value) >= 2:
                    info.available_contexts = int.from_bytes(value[:2], "little")
    ase = AseClient(peer)
    await ase.start()
    if not ase.sink_ase_ids:
        raise LookupError(f"{connection.peer_address} has no Sink ASE")
    return peer, ase, info


def choose_contexts(wanted: int, infos: list[SinkInfo]) -> int:
    """`wanted` (Streaming Audio Contexts for Enable), or Unspecified if a
    device does not offer `wanted` now but does offer Unspecified (BAP lets a
    sink limit what it accepts; the AZ100 offers everything). Unknown or
    empty availability (busy elsewhere?) keeps `wanted`."""
    unspecified = CONTEXTS["unspecified"]
    known = [i.available_contexts for i in infos if i.available_contexts]
    if any(not bits & wanted for bits in known) and all(bits & unspecified for bits in known):
        return unspecified
    return wanted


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
    adapt: bool = False,
) -> Session:
    """Configure and start the sink streams of the (connected, encrypted) devices:
    one per earbud of a set, one or two per headset (plan_streams).

    With `adapt`, the LC3 setting and the audio context follow what the
    devices' PACS offers (le_audio.choose_setting, choose_contexts), so the
    session's setting may differ from `setting`: read session.parameters.
    Without it they are sent as given (the command-line tools)."""
    # Discovery takes several seconds per earbud. Each link has its own
    # GATT client, so discover them together, preserving the member order.
    # A failed or aborted discovery must not leave requests on the other
    # link racing its teardown.
    discovery = [asyncio.create_task(prepare_earbud(connection)) for connection in connections]
    try:
        prepared = await asyncio.gather(*discovery)
    except BaseException:
        for task in discovery:
            task.cancel()
        await asyncio.gather(*discovery, return_exceptions=True)
        raise
    found = [(connection, *result) for connection, result in zip(connections, prepared)]
    for connection, _, _, info in found:
        logger.info("%s: sink locations 0x%x, available contexts %s, %s", connection.peer_address,
                    info.locations,
                    "?" if info.available_contexts is None else f"0x{info.available_contexts:04x}",
                    le_audio.describe_lc3(info.lc3_records))
    if adapt:
        chosen = le_audio.choose_setting(setting, [info.lc3_records for _, _, _, info in found])
        if chosen is None:
            raise UnsupportedHeadphones(
                "these headphones take no LC3 setting this app can send ("
                + " | ".join(le_audio.describe_lc3(info.lc3_records) for _, _, _, info in found) + ")")
        if chosen != setting:
            logger.info("the headphones do not take %s: sending %s instead", setting.name, chosen.name)
        setting = chosen
        offered = choose_contexts(contexts, [info for _, _, _, info in found])
        if offered != contexts:
            logger.info("the headphones do not offer context 0x%04x now: using 0x%04x (unspecified)",
                        contexts, offered)
        contexts = offered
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
    found: list[tuple[Connection, Peer, AseClient, SinkInfo]],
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
    split = len(found) == 2 and all(
        f[3].locations & (LEFT | RIGHT) == LEFT | RIGHT and 2 not in f[3].channel_counts for f in found)
    for index, (connection, peer, ase, info) in enumerate(found):
        plans = ([StreamPlan(ase.sink_ase_ids[0], (LEFT, RIGHT)[index], 1)] if split
                 else plan_streams(info.locations, info.channel_counts, ase.sink_ase_ids))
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


class Interrupted(Exception):
    """unless_set: the event came first."""


async def unless_set(event: asyncio.Event, coroutine: Any) -> Any:
    """Await `coroutine`, but cancel it (its own clean-up still runs) and
    raise Interrupted once `event` is set. Our own cancellation goes through,
    after the coroutine's clean-up."""
    if event.is_set():
        coroutine.close()  # never started: nothing to clean up
        raise Interrupted()
    task = asyncio.ensure_future(coroutine)
    waiter = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
    if task.cancelled() and event.is_set():
        raise Interrupted()
    return task.result()  # also Bumble's CancelledError for a request on a link that dropped


def link_gone(device: Device, connection: Connection) -> bool:
    """True once an earbud's link is gone. Bumble's host forgets the handle
    (and only warns "connection 0x.... not found" for what is sent on it)
    apart from the device, so look at both."""
    host_connections = getattr(getattr(device, "host", None), "connections", None)
    return connection.handle not in device.connections or (
        host_connections is not None and connection.handle not in host_connections
    )


async def close_session(session: Session) -> list[str]:
    """Disable and release the ASEs, drop the CISes and the CIG. Never raises.

    An earbud put back into the case is gone already: asking it to disable
    and release only waits for timeouts (20 s, seen 2026-11-30). Both earbuds
    can also go while this runs: on 2026-12-11 (14:16:51) they went into the
    case together as the stream ended, and three requests to links that had
    just gone ("connection 0x0801 not found") waited 5 s each. So every step
    checks first and ends when its earbud's link does."""
    problems: list[str] = []
    device = session.device
    gone: list[asyncio.Event] = []
    listeners: list[tuple[Connection, Any]] = []
    for earbud in session.earbuds:
        event = asyncio.Event()

        def on_disconnection(_reason: int, event: asyncio.Event = event) -> None:
            event.set()

        earbud.connection.on(earbud.connection.EVENT_DISCONNECTION, on_disconnection)
        listeners.append((earbud.connection, on_disconnection))
        gone.append(event)

    async def step(earbud: Earbud, ended: asyncio.Event, name: str, request: Any) -> bool:
        """request() to `earbud`, unless or until its link is gone (False then)."""
        if ended.is_set() or link_gone(device, earbud.connection):
            ended.set()
            return False
        try:
            await unless_set(ended, asyncio.wait_for(request(), 5))
        except Interrupted:
            problems.append(f"{earbud.side} {name}: the link ended (earbud left)")
            return False
        except asyncio.CancelledError as error:
            if not cancelled_inside():
                raise
            problems.append(f"{earbud.side} {name}: {error!r} (earbud left)")
            return False
        except Exception as error:  # noqa: BLE001
            problems.append(f"{earbud.side} {name}: {error!r}")
        return True

    try:
        for earbud, ended in zip(session.earbuds, gone):
            for name in ("disable", "release"):
                if not await step(earbud, ended, name, lambda: getattr(earbud.ase, name)(earbud.sink_ase_id)):
                    break
        for earbud, ended in zip(session.earbuds, gone):
            # A CIS that is already gone (Bumble drops it from cis_links) only
            # waited 5 s for the controller to refuse its disconnection. It
            # also goes with its earbud's link (step checks that).
            if earbud.cis_link is not None and earbud.cis_link.handle in device.cis_links:
                await step(earbud, ended, "CIS disconnect", earbud.cis_link.disconnect)
    finally:
        for connection, handler in listeners:
            connection.remove_listener(connection.EVENT_DISCONNECTION, handler)
    try:
        await device.send_sync_command(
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

    Bumble has one ISO queue per card session (made at Host.reset), which
    outlives the stream: close() takes the listener off it again. Without
    that every stream of the tray left one more behind (2026-12-06).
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
        self._on_flow: Any = self._flow.set
        queue.on("flow", self._on_flow)

    def close(self) -> None:
        """Stop listening to the queue (safe to call twice)."""
        if self._on_flow is not None:
            self.queue.remove_listener("flow", self._on_flow)
            self._on_flow = None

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
    """Waits until the CIG can take its next SDUs; says which CIS to skip.

    The completions of both CIS normally arrive together. When an earbud does
    not acknowledge an SDU, the AX211 reports that one completion ~11 ms late
    while the other CIS's arrives on time (2026-11-30: send gaps match
    Tx_UnACKed_Packets one to one). At queue depth 1, waiting for it made the
    next SDU miss its ISO event as well. So once one CIS has room, the others
    get `grace_s`; then the SDUs go out anyway.

    The card still sends one SDU per ISO event on a CIS whose completions are
    late (it flushes an unacknowledged SDU at its flush point), so that CIS's
    pending count only looks too high: in a burst of losses it stays one or
    two over its depth. Allowing only one over held up both earbuds until the
    late completion came, so each burst became missed events on both ears
    and a backlog in the capture ring (2026-12-09: up to 95 unacknowledged
    SDUs per 30 s on one earbud, about one missed event for every two late
    sends). Now a lagging CIS may run `lag_allowance` SDUs over its depth.
    Beyond that, or when the card's ISO buffers cannot take every SDU of the
    round at once (Bumble holds back the rest, in order, so they would delay
    the next CIS's), its SDU is skipped for this round (`skipped`) and the
    others go out on time. Without `grace_s` this is the same as waiting on
    each CisPacer in turn.
    """

    def __init__(self, pacers: list[CisPacer], stall_timeout: float,
                 grace_s: float | None = None, clock: Any = time.perf_counter,
                 lag_allowance: int = 2) -> None:
        self.pacers = pacers
        self.stall_timeout = stall_timeout
        self.grace_s = grace_s
        self.clock = clock
        self.lag_allowance = lag_allowance
        self.stalls = 0
        self.late_sends = [0 for _ in pacers]  # sent before this CIS's completion came
        self.one_frame_late: int | None = None  # after grace, before this round's sends
        self.skipped = [0 for _ in pacers]  # not sent: this CIS was too far behind
        self._flow = asyncio.Event()
        self._queues = list({id(p.queue): p.queue for p in pacers}.values())  # Bumble shares one ISO queue
        self._on_flow = self._flow.set
        for queue in self._queues:
            queue.on("flow", self._on_flow)

    def close(self) -> None:
        """Stop listening to the queues (they outlive the stream, see CisPacer)."""
        for queue in self._queues:
            queue.remove_listener("flow", self._on_flow)
        self._queues = []

    async def wait_room(self) -> list[int]:
        """Wait for room; return the indexes of the CIS to skip this round
        (usually none). Encode their frame anyway: the LC3 state goes on."""
        first_room: float | None = None
        self.one_frame_late = None
        while True:
            pending = [p.pending() for p in self.pacers]
            waiting = [i for i, p in enumerate(self.pacers) if pending[i] >= p.depth]
            if not waiting:
                return []
            grace = self.grace_s is not None and len(waiting) < len(self.pacers)
            timeout = self.stall_timeout
            if grace:
                now = self.clock()
                if first_room is None:
                    first_room = now
                timeout = first_room + self.grace_s - now
                if timeout <= 0:
                    return self._send_anyway(pending, waiting)
            self._flow.clear()
            try:
                await asyncio.wait_for(self._flow.wait(), timeout)
            except asyncio.TimeoutError:
                if not grace:
                    self.stalls += 1
                    return []

    def _send_anyway(self, pending: list[int], waiting: list[int]) -> list[int]:
        skip = [i for i in waiting if pending[i] > self.pacers[i].depth + self.lag_allowance]
        free = self._free_buffers()
        if free is not None:
            sending = len(self.pacers) - len(skip)
            for i in sorted((i for i in waiting if i not in skip), key=lambda i: -pending[i]):
                if sending <= free:
                    break
                skip.append(i)  # the most lagging first
                sending -= 1
        for i in waiting:
            if i in skip:
                self.skipped[i] += 1
            else:
                self.late_sends[i] += 1
        if not skip and len(pending) == 2 and len(waiting) == 1:
            i = waiting[0]
            if pending[i] == self.pacers[i].depth and pending[i] == pending[1 - i] + 1:
                self.one_frame_late = i
        return sorted(skip)

    def _free_buffers(self) -> int | None:
        """ISO buffers of the card not yet taken (Bumble's one shared queue),
        or None when that is not known."""
        if len(self._queues) != 1:
            return None
        queue = self._queues[0]
        try:
            return queue.max_in_flight - queue._in_flight - len(queue._packets)  # noqa: SLF001
        except (AttributeError, TypeError):
            return None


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
