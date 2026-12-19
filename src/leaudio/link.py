"""Shared setup for the streaming tools: card, bonded earbuds, unicast session.

    async with earbuds_session(options) as session:
        ...  # both Sink ASEs are Streaming, session.earbuds[i].cis_link ready
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import usb1
from bumble import core, hci
from bumble.device import Connection, Device
from bumble.transport import open_transport
from bumble.transport.common import TransportInitError

from leaudio import card_mode, cards, driver_check, earbuds_info, fetch_firmware, le_audio, unicast
from leaudio.intel_card import make_driver
from leaudio.paths import FIRMWARE_DIR, use_project_firmware_dir

logger = logging.getLogger(__name__)

SETTINGS = {s.name: s for s in le_audio.BAP_LC3_SETTINGS}


class SetupError(Exception):
    pass


# The headphones refuse our keys: they were reset, or paired with something
# that took our bond's place. Pairing them again is the fix.
LOST_BOND_ERRORS = frozenset({hci.HCI_PIN_OR_KEY_MISSING_ERROR, hci.HCI_AUTHENTICATION_FAILURE_ERROR})


class LostBond(SetupError):
    """`member` has no bond here, or no longer accepts ours."""

    def __init__(self, member: str, detail: str) -> None:
        super().__init__(f"{member} no longer accepts this PC ({detail}): pair it again")
        self.member = member


class PeerLeft(Exception):
    """The link dropped while connecting (back into the case, out of range)."""

    def __init__(self, message: str, reason: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason


class Unsupported(SetupError):
    """The headphones take no LC3 setting this app can send."""


class SetupAborted(Exception):
    """The stream setup was given up: `abort` was set (an earbud's link
    dropped, or the tray asked for something)."""


async def unless_aborted(abort: asyncio.Event | None, coroutine: Any) -> Any:
    """Await `coroutine`, but cancel it (its own clean-up still runs) and
    raise SetupAborted once `abort` is set.

    A GATT request on a link that is already gone is never sent (Bumble only
    warns "connection 0x.... not found") and waits for its full timeout:
    stream setup waited 30 s and more for an earbud that had left, and Quit
    (which waits 20 s for the service) exited with both links still open on
    the card (2026-12-10)."""
    if abort is None:
        return await coroutine
    try:
        return await unicast.unless_set(abort, coroutine)
    except unicast.Interrupted:
        raise SetupAborted("stream setup stopped") from None


@dataclasses.dataclass
class LinkOptions:
    setting: le_audio.Lc3Setting = SETTINGS["48_5"]
    transport: str | None = None  # None: the present card's (driver_check.card_transport)
    state_dir: Path = earbuds_info.STATE_DIR
    context: str = "media"
    presentation_delay_us: int | None = None
    retransmission_number: int | None = None
    max_transport_latency_ms: int | None = None
    ccids: tuple[int, ...] = ()  # content control services for the stream (controls.CCID)
    # Follow the headphones' PACS for the LC3 setting and context (the tray);
    # the stream's setting is then session.parameters.setting, not `setting`.
    adapt: bool = False


def parse_member(text: str) -> hci.Address:
    if text.endswith("/P"):
        return hci.Address(text[:-2], hci.Address.PUBLIC_DEVICE_ADDRESS)
    return hci.Address(text.split("/")[0], hci.Address.RANDOM_DEVICE_ADDRESS)


def load_members(state_dir: Path) -> list[str]:
    path = state_dir / "earbuds.json"
    if not path.is_file():
        raise SetupError(f"{path} not found. Pair the earbuds first: leaudio-earbuds-info")
    members = json.loads(path.read_text(encoding="utf-8")).get("members", [])
    if not members:
        raise SetupError(f"No earbuds in {path}. Pair them first: leaudio-earbuds-info")
    return members


async def connect_bonded(device: Device, members: list[str]) -> list[Connection]:
    connections: list[Connection] = []
    for member in members:
        address = parse_member(member)
        if device.keystore is None or await device.keystore.get(str(address)) is None:
            raise SetupError(f"No bond for {member}. Pair first: leaudio-earbuds-info --forget")
        print(f"Connecting to {member}...")
        try:
            connection = await connect_member(device, member)
        except LostBond as error:
            raise SetupError(f"{error} with: leaudio-earbuds-info --forget") from error
        except SetupError:
            raise
        except Exception as error:
            raise SetupError(
                f"Could not connect to {member} ({error!r}). Are both earbuds out of "
                "the case and not connected to another device?"
            ) from error
        connections.append(connection)
    return connections


def describe_session(session: unicast.Session) -> None:
    for entry in session.describe()["earbuds"]:
        cis = entry.get("cis", {})
        print(
            f"  {entry['side']:<5} CIS {entry['cis_id']}: transport latency "
            f"{cis.get('transport_latency_c_to_p_us')} us, ISO interval "
            f"{cis.get('iso_interval_ms')} ms, NSE {cis.get('nse')}, "
            f"FT {cis.get('ft_c_to_p')}, BN {cis.get('bn_c_to_p')}, PDU {cis.get('max_pdu_c_to_p')} B"
        )
    p = session.parameters
    print(
        f"  {p.setting.name} ({p.setting.sampling_frequency_hz} Hz, {p.setting.frame_duration_us / 1000} ms, "
        f"{p.setting.octets_per_codec_frame} B), context 0x{p.contexts:04x}, "
        f"presentation delay {p.presentation_delay_us} us, RTN {p.retransmission_number}, "
        f"max transport latency {p.max_transport_latency_ms} ms"
    )


@contextlib.asynccontextmanager
async def card(
    options: LinkOptions, services: list[Any] | None = None
) -> AsyncIterator[tuple[Any, Device]]:
    """The card on WinUSB, firmware loaded, our LE identity powered on.
    `services` (GATT services, e.g. controls.gatt_services) are served to the
    headphones."""
    use_project_firmware_dir()
    transport_name, model = card_to_open()
    if not fetch_firmware.is_ready(FIRMWARE_DIR):
        raise SetupError("Intel's Bluetooth firmware is not downloaded yet: tray menu > Setup guide "
                         "(or leaudio-fetch-firmware)")
    name = options.transport or transport_name
    if model is not None and not model.tested:
        logger.warning("card: %s; please report how it works (GitHub issue, compatibility report)",
                       model.label)
    # Back from Windows Bluetooth mode the card still runs the firmware
    # Intel's driver loaded, and we keep it: restarting the card into its
    # bootloader to load ours failed once in six times on 2026-12-02 (the card
    # stayed off the USB bus until Windows restarted). Bumble then only
    # applies the DDC. After a PC start the card loads ours, as before.
    with contextlib.suppress(OSError):
        card_mode.RELOAD_FIRMWARE_FLAG.unlink(missing_ok=True)  # left by older versions
    transport = await _open_card_transport(name)
    async with transport:
        identity = earbuds_info.load_identity(options.state_dir)
        device = earbuds_info.make_device(transport, identity, options.state_dir)
        for service in services or []:
            device.add_service(service)
        print("Loading firmware / resetting the card...")
        await asyncio.wait_for(
            device.host.reset(driver_factory=lambda h: make_driver(h, transport.source)), 120
        )
        await asyncio.wait_for(device.power_on(), 30)
        unicast.high_resolution_timers()
        try:
            yield transport, device
        finally:
            unicast.end_high_resolution_timers()


def card_to_open() -> tuple[str, cards.CardModel | None]:
    """(Bumble transport, model) of the present card, or SetupError saying
    why it cannot be used.

    SetupAPI first (card_mode.present_card, well under a second): the
    usual case, exactly one known card on WinUSB. Anything else goes to
    PowerShell's fuller look (driver_check.read_state, about 2 s on
    2026-12-06), which names the problem: stuck, missing, several cards,
    another driver. If Windows cannot be asked at all, the AX211, as before."""
    try:
        present = card_mode.present_card()
    except (OSError, card_mode.ModeError):  # SeveralCards included: read_state explains it
        present = None
    if present is not None and present.service.lower() == "winusb":
        return present.model.transport, present.model
    state = driver_check.read_state()
    if state.kind not in (driver_check.WINUSB, driver_check.UNKNOWN):
        raise SetupError(driver_check.describe(state))
    return driver_check.card_transport(state), state.card


async def _open_card_transport(name: str) -> Any:
    """Open the card (Bumble transport `name`), or SetupError saying why it
    could not be opened."""
    try:
        return await open_transport(name)
    except (TransportInitError, usb1.USBError, ValueError) as error:
        last = error
    if card_mode.restart_pending():
        raise SetupError(
            "The switch to LE Audio is not finished: Windows' own Bluetooth still runs on the card. "
            "Tray menu > Card mode > LE Audio again, or restart Windows."
        ) from last
    raise SetupError(
        f"Could not open the Bluetooth card ({name}: {last!r}). Another program may be "
        "using it, for example a second copy of this app or one of its command-line tools."
    ) from last


async def connect_bounded(
    device: Device, address: hci.Address, timeout: float, interrupt: asyncio.Event | None = None
) -> Connection:
    """device.connect() that gives up after about `timeout` in every case.

    When the keystore has the peer's IRK, Bumble (c58b8f6, connect_le) first
    scans for an advertisement that resolves to `address`, with no time limit
    (find_peer_by_identity_address), and `timeout` covers only the LE Create
    Connection after it: headphones in their case kept the caller waiting
    forever. That scan is safe to cancel (it stops scanning when it ends).
    The Create Connection is not (the controller would go on connecting,
    earbuds_info.connect_and_secure), so this cancels only while Bumble is
    still scanning and leaves the rest to Bumble's own timeout. `interrupt`
    (set by a request from the tray) gives up the same way, at once.
    """
    loop = asyncio.get_running_loop()
    attempt = asyncio.ensure_future(device.connect(address, timeout=timeout))
    give_up = loop.time() + timeout
    try:
        while True:
            done, _ = await asyncio.wait({attempt}, timeout=0.1)
            if done:
                return attempt.result()
            stop = loop.time() >= give_up or (interrupt is not None and interrupt.is_set())
            if stop and device.is_scanning and not device.is_le_connecting:
                attempt.cancel()
                await asyncio.wait({attempt})
                if attempt.cancelled():
                    raise core.TimeoutError()
                return attempt.result()  # it finished just before the cancel
    except asyncio.CancelledError:
        attempt.cancel()
        raise


async def connect_member(
    device: Device, member: str, timeout: float = 20, interrupt: asyncio.Event | None = None
) -> Connection:
    """Connect and encrypt one bonded earbud. Raises core.TimeoutError if it
    does not show up within about `timeout`, LostBond if we have no bond or it
    refuses ours, PeerLeft if the link drops while encrypting."""
    address = parse_member(member)
    if device.keystore is None or await device.keystore.get(str(address)) is None:
        raise LostBond(member, "no bond stored")
    connection = await connect_bounded(device, address, timeout, interrupt)
    reasons: list[int] = []

    def on_disconnection(reason: int) -> None:
        reasons.append(reason)

    connection.on(connection.EVENT_DISCONNECTION, on_disconnection)
    try:
        await asyncio.wait_for(unless_aborted(interrupt, connection.encrypt()), 20)
    except hci.HCI_Error as error:
        await disconnect_quietly(connection)
        if error.error_code in LOST_BOND_ERRORS:
            raise LostBond(member, hci.HCI_Constant.error_name(error.error_code)) from error
        if error.error_code in (
            hci.HCI_CONNECTION_TIMEOUT_ERROR,
            hci.HCI_REMOTE_USER_TERMINATED_CONNECTION_ERROR,
            hci.HCI_REMOTE_DEVICE_TERMINATED_CONNECTION_DUE_TO_LOW_RESOURCES_ERROR,
            hci.HCI_REMOTE_DEVICE_TERMINATED_CONNECTION_DUE_TO_POWER_OFF_ERROR,
        ):
            raise PeerLeft(f"{member} failed while encrypting: {error}", error.error_code) from error
        raise
    except (TimeoutError, core.TimeoutError) as error:
        await disconnect_quietly(connection)
        raise PeerLeft(f"{member} timed out while encrypting") from error
    except asyncio.CancelledError:
        # Bumble cancels the encryption when the link drops (cancel_on_disconnection).
        await disconnect_quietly(connection)
        if not unicast.cancelled_inside():
            raise
        if reasons and reasons[0] in LOST_BOND_ERRORS:
            raise LostBond(member, hci.HCI_Constant.error_name(reasons[0])) from None
        raise PeerLeft(f"{member} disconnected while encrypting", reasons[0] if reasons else None) from None
    except BaseException:
        await disconnect_quietly(connection)
        raise
    finally:
        connection.remove_listener(connection.EVENT_DISCONNECTION, on_disconnection)
    return connection


async def disconnect_quietly(connection: Connection) -> None:
    device = getattr(connection, "device", None)
    if device is not None and connection.handle not in device.connections:
        return  # already gone: asking the controller only earns a warning
    try:
        await asyncio.wait_for(connection.disconnect(), 5)
    except Exception:  # noqa: BLE001 - already gone or the card is going away
        pass


@contextlib.asynccontextmanager
async def streaming(
    device: Device,
    connections: list[Connection],
    options: LinkOptions,
    report: dict[str, Any] | None = None,
    transport: Any = None,
    abort: asyncio.Event | None = None,
) -> AsyncIterator[unicast.Session]:
    """Both (or one) Sink ASEs Streaming on the connected earbuds. Setting
    `abort` stops the setup at once (SetupAborted, unless_aborted)."""
    setting = options.setting
    session = None
    try:
        gone = [c for c in connections if c.handle not in device.connections]
        if gone:  # left between connecting and now: nothing would answer
            raise SetupAborted(f"{gone[0].peer_address} is no longer connected")
        print(
            f"Setting up streams ({setting.name}: {setting.sampling_frequency_hz} Hz, "
            f"{setting.frame_duration_us / 1000} ms, {setting.octets_per_codec_frame} B)..."
        )
        try:
            session = await unless_aborted(abort, unicast.open_session(
                device,
                connections,
                setting,
                contexts=unicast.CONTEXTS[options.context],
                presentation_delay_us=options.presentation_delay_us,
                retransmission_number=options.retransmission_number,
                max_transport_latency_ms=options.max_transport_latency_ms,
                ccids=options.ccids,
                adapt=options.adapt,
            ))
        except unicast.UnsupportedHeadphones as error:
            raise Unsupported(f"{error}. Please report the headphones' name and this message "
                              "(GitHub issue, compatibility report)") from error
        session.transport = transport
        if report is not None:
            report["session"] = session.describe()
        describe_session(session)
        yield session
    finally:
        if session is not None:
            problems = await unicast.close_session(session)
            if problems and report is not None:
                report["close_problems"] = problems


@contextlib.asynccontextmanager
async def earbuds_session(
    options: LinkOptions, report: dict[str, Any] | None = None
) -> AsyncIterator[unicast.Session]:
    """Card up, both bonded earbuds connected, both Sink ASEs Streaming."""
    members = load_members(options.state_dir)
    async with card(options) as (transport, device):
        connections = await connect_bonded(device, members)
        try:
            async with streaming(device, connections, options, report, transport) as session:
                yield session
        finally:
            for connection in connections:
                await disconnect_quietly(connection)
