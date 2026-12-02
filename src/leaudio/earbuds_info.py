"""Stage 2: find LE Audio earbuds (first: the AZ100), pair with them and read their LE Audio limits.

For each earbud:
  1. scan for LE Audio advertisers (ASCS/CAS/PACS service data, RSI, name),
  2. connect and pair (LE Secure Connections, Just Works, bonding; keys are
     kept in state/keys.json, so later runs only encrypt),
  3. read GAP/DIS/battery, PACS (codecs, rates, frame durations, octets,
     audio locations, contexts), ASCS (ASE count and state) and CSIS (set size,
     rank, SIRK),
  4. probe a Sink ASE with Config Codec for every LC3 setting the PAC allows
     and every target latency. The Codec Configured state carries the
     earbud's presentation delay range, preferred retransmissions, max
     transport latency and PHY. That is the real latency floor. The ASE is
     released afterwards; no audio stream is created.

The second earbud is found through its Resolvable Set Identifier (CSIS) using
the SIRK read from the first one.

Exit codes: 0 at least one earbud read, 1 none found or read, 2 setup problem.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import logging
import secrets
import sys
import time
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import usb1
from bumble import gatt, hci
from bumble.device import Connection, Device, DeviceConfiguration, Peer
from bumble.keys import JsonKeyStore
from bumble.pairing import PairingConfig, PairingDelegate
from bumble.profiles.battery_service import BatteryServiceProxy
from bumble.profiles.csip import CoordinatedSetIdentificationProxy
from bumble.profiles.device_information_service import DeviceInformationServiceProxy
from bumble.profiles.gap import GenericAccessServiceProxy
from bumble.transport import open_transport
from bumble.transport.common import TransportInitError

from leaudio import driver_check, le_audio
from leaudio.ascs_client import AseClient
from leaudio.intel_card import make_driver
from leaudio.paths import REPORTS_DIR, STATE_DIR, use_project_firmware_dir, write_text_atomic

logger = logging.getLogger(__name__)

# STATE_DIR (re-exported): pairing keys, identity, saved headphones, service.json.
EXIT_OK = 0
EXIT_NOTHING_READ = 1
EXIT_SETUP = 2

NAME_HINTS = ("az100", "technics", "eah-")


class SetupError(Exception):
    pass


async def _timed(awaitable: Awaitable[Any], seconds: float, what: str) -> Any:
    try:
        return await asyncio.wait_for(awaitable, seconds)
    except asyncio.TimeoutError:
        raise TimeoutError(f"timed out after {seconds:.0f} s while {what}") from None


# -----------------------------------------------------------------------------
# Our identity: a random static address + IRK, created once, kept in state/
# -----------------------------------------------------------------------------
def load_identity(state_dir: Path) -> dict[str, str]:
    """A stable identity for this PC's LE Audio source.

    A random static address, not the card's public address: Windows already
    bonded the earbuds with the public address, and using a new identity keeps
    that bond intact for when the card goes back to the Intel driver.
    """
    path = state_dir / "identity.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    raw = bytearray(secrets.token_bytes(6))
    raw[0] |= 0xC0  # random static: two most significant bits set
    identity = {
        "address": ":".join(f"{b:02X}" for b in raw),
        "irk": secrets.token_bytes(16).hex(),
    }
    write_text_atomic(path, json.dumps(identity, indent=2) + "\n")
    return identity


def make_device(transport: Any, identity: dict[str, str], state_dir: Path) -> Device:
    config = DeviceConfiguration()
    config.load_from_dict(
        {"name": "Windows LE Audio", "address": identity["address"], "irk": identity["irk"]}
    )
    config.cis_enabled = True  # sets the ISO host-support bit some sinks look at
    device = Device.from_config_with_hci(config, transport.source, transport.sink)
    device.keystore = JsonKeyStore(
        namespace=identity["address"], filename=str(state_dir / "keys.json")
    )
    device.pairing_config_factory = just_works_pairing
    return device


def just_works_pairing(_connection: Connection | None = None) -> PairingConfig:
    """LE Secure Connections, Just Works (earbuds have no display), bonding.

    The identity address we hand out must be the static random address we
    connect from. Without identity_address_type, Bumble sends the card's
    public address, the earbuds bond that identity, and then ignore our
    connections from the static address (seen 2026-11-30).
    """
    return PairingConfig(
        sc=True,
        mitm=False,
        bonding=True,
        delegate=PairingDelegate(
            io_capability=PairingDelegate.IoCapability.NO_OUTPUT_NO_INPUT
        ),
        identity_address_type=PairingConfig.AddressType.RANDOM,
    )


# -----------------------------------------------------------------------------
# Scanning
# -----------------------------------------------------------------------------
def describe_ad(ad_structures: list[tuple[int, bytes]]) -> dict[str, Any]:
    """Pick out what matters for LE Audio from advertising data structures."""
    info: dict[str, Any] = {}
    for ad_type, value in ad_structures:
        ad_type = int(ad_type)
        value = bytes(value)
        if ad_type in (0x08, 0x09):
            info["name"] = value.decode("utf-8", "replace")
        elif ad_type in (0x02, 0x03):
            uuids = info.setdefault("service_uuids", [])
            for i in range(0, len(value) - 1, 2):
                uuids.append(int.from_bytes(value[i : i + 2], "little"))
        elif ad_type == 0x16 and len(value) >= 2:
            uuid = int.from_bytes(value[:2], "little")
            info.setdefault("service_data", {})[f"0x{uuid:04X}"] = value[2:].hex()
        elif ad_type == 0x2E:
            info["rsi"] = value.hex()
        elif ad_type == 0x19 and len(value) >= 2:
            info["appearance"] = f"0x{int.from_bytes(value[:2], 'little'):04X}"
        elif ad_type == 0xFF and len(value) >= 2:
            info["manufacturer_id"] = f"0x{int.from_bytes(value[:2], 'little'):04X}"
    return info


def is_candidate(info: dict[str, Any]) -> bool:
    audio_uuids = set(le_audio.LE_AUDIO_SERVICE_UUIDS)
    if audio_uuids & set(info.get("service_uuids", [])):
        return True
    data_uuids = {int(k, 16) for k in info.get("service_data", {})}
    if audio_uuids & data_uuids:
        return True
    if "rsi" in info:
        return True
    name = info.get("name", "").lower()
    return any(hint in name for hint in NAME_HINTS)


@dataclass
class Candidate:
    address: hci.Address
    info: dict[str, Any] = field(default_factory=dict)
    rssi: int = -127
    connectable: bool = False
    seen: int = 0

    def merge(self, info: dict[str, Any], rssi: int, connectable: bool) -> None:
        for key, value in info.items():
            if isinstance(value, dict):
                self.info.setdefault(key, {}).update(value)
            elif isinstance(value, list):
                merged = self.info.setdefault(key, [])
                merged.extend(v for v in value if v not in merged)
            else:
                self.info[key] = value
        self.rssi = max(self.rssi, rssi)
        self.connectable = self.connectable or connectable
        self.seen += 1

    def to_json(self) -> dict[str, Any]:
        return {
            "address": str(self.address),
            "rssi": self.rssi,
            "connectable": self.connectable,
            "seen": self.seen,
            **self.info,
        }


async def scan(
    device: Device,
    seconds: float,
    stop_when: Any = None,
) -> dict[str, Candidate]:
    candidates: dict[str, Candidate] = {}
    done = asyncio.Event()

    def on_advertisement(advertisement: Any) -> None:
        info = describe_ad(advertisement.data.ad_structures)
        if not is_candidate(info):
            return
        key = str(advertisement.address)
        candidate = candidates.setdefault(key, Candidate(advertisement.address))
        candidate.merge(info, advertisement.rssi, advertisement.is_connectable)
        if stop_when is not None and stop_when(candidate):
            done.set()

    device.on(device.EVENT_ADVERTISEMENT, on_advertisement)
    await device.start_scanning(active=True, filter_duplicates=False)
    try:
        await asyncio.wait_for(done.wait(), seconds)
    except asyncio.TimeoutError:
        pass
    finally:
        await device.stop_scanning()
        device.remove_listener(device.EVENT_ADVERTISEMENT, on_advertisement)
    return candidates


def print_candidates(candidates: dict[str, Candidate]) -> None:
    if not candidates:
        print("  (none)")
    for candidate in sorted(candidates.values(), key=lambda c: -c.rssi):
        info = candidate.info
        services = sorted(
            {
                le_audio.LE_AUDIO_SERVICE_UUIDS.get(u, f"0x{u:04X}")
                for u in info.get("service_uuids", [])
            }
            | {
                le_audio.LE_AUDIO_SERVICE_UUIDS.get(int(k, 16), k) + "(data)"
                for k in info.get("service_data", {})
            }
        )
        print(
            f"  {candidate.address}  rssi {candidate.rssi:4d}  "
            f"{'connectable' if candidate.connectable else 'not connectable'}  "
            f"name={info.get('name', '-')!r}  rsi={'yes' if 'rsi' in info else 'no'}  "
            f"{' '.join(services)}"
        )


# -----------------------------------------------------------------------------
# GATT reading
# -----------------------------------------------------------------------------
async def read_raw(characteristic: Any, timeout: float = 10.0) -> bytes:
    return bytes(await _timed(characteristic.read_value(), timeout, "reading a characteristic"))


def first_characteristic(peer: Peer, service_uuid: Any, char_uuid: Any) -> Any | None:
    for service in peer.get_services_by_uuid(service_uuid):
        if found := service.get_characteristics_by_uuid(char_uuid):
            return found[0]
    return None


async def _try(target: dict[str, Any], key: str, coro: Awaitable[Any]) -> None:
    try:
        target[key] = await coro
    except Exception as error:  # noqa: BLE001 - keep going, record the failure
        logger.debug("%s failed", key, exc_info=True)
        target[key] = {"error": repr(error)}


async def read_device_info(peer: Peer) -> dict[str, Any]:
    info: dict[str, Any] = {}
    if gap := peer.create_service_proxy(GenericAccessServiceProxy):
        await _try(info, "device_name", gap.device_name.read_value())
    if dis := peer.create_service_proxy(DeviceInformationServiceProxy):
        for key in (
            "manufacturer_name",
            "model_number",
            "hardware_revision",
            "firmware_revision",
            "software_revision",
        ):
            if (proxy := getattr(dis, key, None)) is not None:
                await _try(info, key, proxy.read_value())
    if battery := peer.create_service_proxy(BatteryServiceProxy):
        await _try(info, "battery_level", battery.battery_level.read_value())
    return {k: (v.decode("utf-8", "replace") if isinstance(v, bytes) else v) for k, v in info.items()}


async def read_pacs(peer: Peer) -> dict[str, Any]:
    service = gatt.GATT_PUBLISHED_AUDIO_CAPABILITIES_SERVICE
    pacs: dict[str, Any] = {}
    readers = {
        "sink_pac": (gatt.GATT_SINK_PAC_CHARACTERISTIC, le_audio.pac_records),
        "source_pac": (gatt.GATT_SOURCE_PAC_CHARACTERISTIC, le_audio.pac_records),
        "sink_audio_locations": (
            gatt.GATT_SINK_AUDIO_LOCATION_CHARACTERISTIC,
            lambda d: {"bits": f"0x{int.from_bytes(d, 'little'):08x}",
                       "names": le_audio.audio_locations(int.from_bytes(d, "little"))},
        ),
        "source_audio_locations": (
            gatt.GATT_SOURCE_AUDIO_LOCATION_CHARACTERISTIC,
            lambda d: {"bits": f"0x{int.from_bytes(d, 'little'):08x}",
                       "names": le_audio.audio_locations(int.from_bytes(d, "little"))},
        ),
        "available_audio_contexts": (
            gatt.GATT_AVAILABLE_AUDIO_CONTEXTS_CHARACTERISTIC,
            le_audio.audio_contexts,
        ),
        "supported_audio_contexts": (
            gatt.GATT_SUPPORTED_AUDIO_CONTEXTS_CHARACTERISTIC,
            le_audio.audio_contexts,
        ),
    }
    for key, (uuid, parse) in readers.items():
        characteristic = first_characteristic(peer, service, uuid)
        if characteristic is None:
            continue
        try:
            raw = await read_raw(characteristic)
            pacs[key] = parse(raw)
            pacs[f"{key}_raw"] = raw.hex()
        except Exception as error:  # noqa: BLE001
            pacs[key] = {"error": repr(error)}
    return pacs


async def read_csis(peer: Peer) -> tuple[dict[str, Any], bytes | None]:
    proxy = peer.create_service_proxy(CoordinatedSetIdentificationProxy)
    if proxy is None:
        return {"present": False}, None
    csis: dict[str, Any] = {"present": True}
    sirk: bytes | None = None
    try:
        sirk_type, sirk = await _timed(
            proxy.read_set_identity_resolving_key(), 10, "reading the SIRK"
        )
        csis["sirk_type"] = sirk_type.name
    except Exception as error:  # noqa: BLE001
        csis["sirk_error"] = repr(error)
    for key in ("coordinated_set_size", "set_member_rank", "set_member_lock"):
        if (characteristic := getattr(proxy, key, None)) is not None:
            try:
                raw = await read_raw(characteristic)
                csis[key] = raw[0] if raw else None
            except Exception as error:  # noqa: BLE001
                csis[key] = {"error": repr(error)}
    return csis, sirk


async def probe_latency(
    client: AseClient, pacs: dict[str, Any], target_latencies: list[int]
) -> list[dict[str, Any]]:
    """Config Codec on the first Sink ASE for every allowed LC3 setting."""
    if not client.sink_ase_ids:
        return []
    ase_id = client.sink_ase_ids[0]
    records = pacs.get("sink_pac") if isinstance(pacs.get("sink_pac"), list) else []
    bits_text = (pacs.get("sink_audio_locations") or {}).get("bits", "0x1")
    allocation = int(bits_text, 16) or 0x1
    # One channel per earbud: keep only the lowest location bit.
    allocation &= -allocation
    probes: list[dict[str, Any]] = []
    for setting in le_audio.probe_settings(records):
        for target_latency in target_latencies:
            entry: dict[str, Any] = {
                "ase_id": ase_id,
                "setting": setting.name,
                "sampling_frequency_hz": setting.sampling_frequency_hz,
                "frame_duration_us": setting.frame_duration_us,
                "octets_per_codec_frame": setting.octets_per_codec_frame,
                "target_latency": le_audio.TARGET_LATENCY[target_latency],
            }
            try:
                entry.update(
                    await client.config_codec(ase_id, setting, allocation, target_latency)
                )
            except Exception as error:  # noqa: BLE001
                entry["error"] = repr(error)
            probes.append(entry)
    try:
        await client.release(ase_id)
    except Exception as error:  # noqa: BLE001
        logger.warning("releasing ASE %s failed: %r", ase_id, error)
    return probes


async def read_earbud(
    connection: Connection, probe: bool = True, target_latencies: list[int] | None = None
) -> tuple[dict[str, Any], bytes | None]:
    """Everything stage 2 wants from one connected, encrypted earbud."""
    report: dict[str, Any] = {}
    peer = Peer(connection)
    try:
        report["att_mtu"] = await _timed(peer.request_mtu(247), 10, "exchanging MTU")
    except Exception as error:  # noqa: BLE001
        report["att_mtu"] = {"error": repr(error)}
    await _timed(peer.discover_services(), 20, "discovering services")
    for service in peer.services:
        await _timed(service.discover_characteristics(), 20, "discovering characteristics")
    report["services"] = sorted(
        {
            le_audio.LE_AUDIO_SERVICE_UUIDS.get(
                int.from_bytes(bytes(s.uuid), "little") if len(bytes(s.uuid)) == 2 else -1,
                str(s.uuid),
            )
            for s in peer.services
        }
    )
    report["device"] = await read_device_info(peer)
    report["pacs"] = await read_pacs(peer)
    report["csis"], sirk = await read_csis(peer)
    try:
        client = AseClient(peer)
        report["ascs"] = await client.start()
        if probe:
            report["latency_probes"] = await probe_latency(
                client, report["pacs"], target_latencies or [1, 2, 3]
            )
    except LookupError:
        report["ascs"] = {"present": False}
    except Exception as error:  # noqa: BLE001
        report["ascs_error"] = repr(error)
    return report, sirk


# -----------------------------------------------------------------------------
# Connecting and pairing
# -----------------------------------------------------------------------------
class LinkLost(Exception):
    pass


def track_disconnection(connection: Connection, entry: dict[str, Any]) -> None:
    started = time.perf_counter()

    def on_disconnection(reason: int) -> None:
        entry["disconnected_after_s"] = round(time.perf_counter() - started, 2)
        entry["disconnect_reason"] = hci.HCI_Constant.error_name(reason)
        print(f"  link dropped: {entry['disconnect_reason']}")

    connection.on(connection.EVENT_DISCONNECTION, on_disconnection)


async def connect_and_secure(
    device: Device, candidate: Candidate, entry: dict[str, Any]
) -> tuple[Connection, str]:
    # Bumble's own timeout sends LE Create Connection Cancel. Cancelling the
    # coroutine from outside does not, and the controller then keeps trying and
    # connects later on its own (seen 2026-11-30).
    try:
        connection = await device.connect(candidate.address, timeout=20)
    except Exception as error:
        raise ConnectionError(
            f"could not connect to {candidate.address} within 20 s ({error!r}); "
            "is the earbud out of the case and not connected to another device?"
        ) from error
    track_disconnection(connection, entry)
    entry["connection_parameters"] = {
        "interval_ms": getattr(connection.parameters, "connection_interval", None),
        "latency": getattr(connection.parameters, "peripheral_latency", None),
        "supervision_timeout_ms": getattr(connection.parameters, "supervision_timeout", None),
    }
    keys = await device.keystore.get(str(connection.peer_address)) if device.keystore else None
    if keys is not None:
        try:
            await _timed(connection.encrypt(), 20, "encrypting with stored keys")
            return connection, "encrypted with stored keys"
        except Exception as error:  # noqa: BLE001
            logger.warning("encryption with stored keys failed (%r), pairing again", error)
    await _timed(connection.pair(), 40, "pairing")
    return connection, "paired"


def summarize_latency(probes: list[dict[str, Any]]) -> dict[str, Any] | None:
    ok = [p for p in probes if p.get("state", {}).get("state") == "CODEC_CONFIGURED"]
    if not ok:
        return None
    best = min(
        ok,
        key=lambda p: (
            p["state"]["presentation_delay_min_us"],
            p["state"]["max_transport_latency_ms"],
        ),
    )
    state = best["state"]
    return {
        "setting": best["setting"],
        "target_latency": best["target_latency"],
        "frame_duration_us": best["frame_duration_us"],
        "presentation_delay_min_us": state["presentation_delay_min_us"],
        "preferred_presentation_delay_min_us": state["preferred_presentation_delay_min_us"],
        "max_transport_latency_ms": state["max_transport_latency_ms"],
        "preferred_retransmission_number": state["preferred_retransmission_number"],
        "preferred_phy": state["preferred_phy"],
        "rough_end_to_end_ms": round(
            best["frame_duration_us"] / 1000
            + state["max_transport_latency_ms"]
            + state["presentation_delay_min_us"] / 1000,
            1,
        ),
    }


def print_earbud(address: str, how: str, report: dict[str, Any]) -> None:
    device = report.get("device", {})
    print(f"\nEarbud {address} ({how})")
    print(
        f"  name: {device.get('device_name')}  model: {device.get('model_number')}  "
        f"firmware: {device.get('firmware_revision')}  battery: {device.get('battery_level')}"
    )
    pacs = report.get("pacs", {})
    locations = (pacs.get("sink_audio_locations") or {}).get("names")
    print(f"  sink audio location: {locations}")
    for record in pacs.get("sink_pac", []) if isinstance(pacs.get("sink_pac"), list) else []:
        caps = record.get("capabilities", {})
        print(
            f"  sink PAC: {record.get('codec')} rates={caps.get('sampling_frequencies_hz')} "
            f"frames_us={caps.get('frame_durations_us')} "
            f"octets={caps.get('octets_per_frame')} channels={caps.get('channel_counts')} "
            f"frames/SDU={caps.get('max_codec_frames_per_sdu')}"
        )
    contexts = pacs.get("available_audio_contexts", {})
    print(f"  available contexts (sink): {contexts.get('sink') if isinstance(contexts, dict) else contexts}")
    csis = report.get("csis", {})
    print(
        f"  CSIS: size={csis.get('coordinated_set_size')} rank={csis.get('set_member_rank')} "
        f"sirk={csis.get('sirk_type', csis.get('sirk_error'))}"
    )
    ascs_info = report.get("ascs", {})
    if isinstance(ascs_info, dict) and "sink" in ascs_info:
        print(f"  ASEs: {len(ascs_info['sink'])} sink, {len(ascs_info['source'])} source")
    probes = report.get("latency_probes", [])
    if probes:
        print("  Config Codec probes (presentation delay min/pref.min, max transport latency, RTN, PHY):")
        for p in probes:
            s = p.get("state", {})
            if s.get("state") == "CODEC_CONFIGURED":
                print(
                    f"    {p['setting']:>4} {p['target_latency']:<16} "
                    f"PD {s['presentation_delay_min_us']:>6}/{s['preferred_presentation_delay_min_us']:>6} us  "
                    f"MTL {s['max_transport_latency_ms']:>3} ms  RTN {s['preferred_retransmission_number']}  "
                    f"PHY {','.join(s['preferred_phy'])}"
                )
            else:
                print(f"    {p['setting']:>4} {p['target_latency']:<16} {p.get('response', p.get('error'))}")
    if summary := report.get("latency_summary"):
        print(
            f"  Lowest: {summary['setting']} {summary['target_latency']}: presentation delay "
            f"{summary['presentation_delay_min_us']} us, max transport latency "
            f"{summary['max_transport_latency_ms']} ms; rough end-to-end "
            f"~{summary['rough_end_to_end_ms']} ms (frame + max transport latency + min PD)"
        )


# -----------------------------------------------------------------------------
# Main flow
# -----------------------------------------------------------------------------
async def run(args: argparse.Namespace, report: dict[str, Any]) -> int:
    use_project_firmware_dir()
    state = driver_check.read_state()
    if state.kind not in (driver_check.WINUSB, driver_check.UNKNOWN):
        raise SetupError(driver_check.describe(state))
    name = args.transport or driver_check.card_transport(state)

    try:
        transport = await open_transport(name)
    except (TransportInitError, usb1.USBError, ValueError) as error:
        raise SetupError(f"Could not open {name}: {error!r}") from error

    async with transport:
        identity = load_identity(args.state_dir)
        device = make_device(transport, identity, args.state_dir)
        print("Loading firmware / resetting the card...")
        await _timed(
            device.host.reset(driver_factory=lambda h: make_driver(h, transport.source)),
            120,
            "loading firmware",
        )
        await _timed(device.power_on(), 30, "powering on")
        report["our_address"] = identity["address"]
        if args.forget and device.keystore is not None:
            forgotten = [name for name, _ in await device.keystore.get_all()]
            await device.keystore.delete_all()
            report["forgotten_bonds"] = forgotten
            print(f"Forgot stored bonds: {forgotten or 'none'}")

        print(f"Scanning for {args.scan_seconds:.0f} s...")
        candidates = await scan(device, args.scan_seconds)
        report["scan"] = [c.to_json() for c in candidates.values()]
        print_candidates(candidates)
        if args.scan_only:
            return EXIT_OK if candidates else EXIT_NOTHING_READ

        ordered = [
            c for c in sorted(candidates.values(), key=lambda c: -c.rssi) if c.connectable
        ]
        if args.address:
            wanted = {a.upper() for a in args.address}
            ordered = [c for c in ordered if str(c.address).split("/")[0].upper() in wanted]
        if not ordered:
            print("\nNo connectable LE Audio device found. Are the earbuds in pairing mode?")
            return EXIT_NOTHING_READ

        earbuds: list[dict[str, Any]] = []
        report["earbuds"] = earbuds  # filled in as we go, saved even on errors
        connections: list[Connection] = []
        sirk: bytes | None = None
        tried: set[str] = set()
        try:
            queue = list(ordered)
            while queue and len(earbuds) < args.max_earbuds:
                candidate = queue.pop(0)
                key = str(candidate.address)
                if key in tried:
                    continue
                tried.add(key)
                print(f"\nConnecting to {candidate.address} ({candidate.info.get('name', '?')})...")
                entry: dict[str, Any] = {"advertised_address": key}
                earbuds.append(entry)
                try:
                    connection, how = await connect_and_secure(device, candidate, entry)
                    connections.append(connection)
                    entry["security"] = how
                    entry["peer_address"] = str(connection.peer_address)
                    print(f"  {how}")
                    data, earbud_sirk = await read_earbud(connection, not args.no_probe)
                    entry.update(data)
                    if data.get("latency_probes"):
                        entry["latency_summary"] = summarize_latency(data["latency_probes"])
                    print_earbud(entry["peer_address"], how, entry)
                    sirk = sirk or earbud_sirk
                except asyncio.CancelledError:
                    # Bumble cancels pending GATT requests when the link drops.
                    task = asyncio.current_task()
                    if task is not None and task.cancelling():
                        raise
                    entry["error"] = f"link lost ({entry.get('disconnect_reason', 'unknown reason')})"
                    print(f"  failed: {entry['error']}")
                except Exception as error:  # noqa: BLE001
                    entry["error"] = repr(error)
                    print(f"  failed: {error}")

                # Use the SIRK to find the other member of the set.
                if sirk and len(earbuds) < args.max_earbuds:
                    def is_member(c: Candidate) -> bool:
                        rsi = c.info.get("rsi")
                        return (
                            str(c.address) not in tried
                            and c.connectable
                            and rsi is not None
                            and le_audio.rsi_matches(sirk, bytes.fromhex(rsi))
                        )

                    members = [c for c in candidates.values() if is_member(c)]
                    if not members:
                        print("\nLooking for the other earbud of the set (RSI)...")
                        more = await scan(device, args.scan_seconds, stop_when=is_member)
                        candidates.update(more)
                        members = [c for c in more.values() if is_member(c)]
                    if members:
                        entry["set_member_found"] = str(members[0].address)
                        queue.insert(0, members[0])
        finally:
            for connection in connections:
                try:
                    await _timed(connection.disconnect(), 5, "disconnecting")
                except Exception:  # noqa: BLE001
                    pass
            if args.state_dir and sirk:
                save_set_state(args.state_dir, sirk, earbuds)

    read_ok = [e for e in earbuds if "error" not in e]
    return EXIT_OK if read_ok else EXIT_NOTHING_READ


def save_set_state(state_dir: Path, sirk: bytes, earbuds: list[dict[str, Any]]) -> None:
    """Keep the SIRK and member addresses for later stages (state/ is not in git)."""
    path = state_dir / "earbuds.json"
    data = {
        "sirk": sirk.hex(),
        "members": [e.get("peer_address") for e in earbuds if e.get("peer_address")],
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    state_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Pair LE Audio earbuds and read their LE Audio limits.")
    parser.add_argument("--transport", default=None,
                        help="Bumble transport (default: the present card's, e.g. usb:8087:0033)")
    parser.add_argument("--scan-seconds", type=float, default=15.0)
    parser.add_argument("--scan-only", action="store_true", help="only list LE Audio advertisers")
    parser.add_argument(
        "--address", action="append", help="only connect to this address (repeatable)"
    )
    parser.add_argument("--max-earbuds", type=int, default=2)
    parser.add_argument("--no-probe", action="store_true", help="skip the Config Codec probes")
    parser.add_argument(
        "--forget", action="store_true", help="delete stored bonds first (pair from scratch)"
    )
    parser.add_argument("--state-dir", type=Path, default=STATE_DIR, help="default: state/")
    parser.add_argument("--reports-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    report: dict[str, Any] = {
        "tool": "leaudio-earbuds-info",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    started = time.perf_counter()
    try:
        exit_code = asyncio.run(run(args, report))
    except (SetupError, TimeoutError) as error:
        print(f"\n{error}", file=sys.stderr)
        report["error"] = str(error)
        exit_code = EXIT_SETUP
    except KeyboardInterrupt:
        report["error"] = "interrupted"
        exit_code = EXIT_SETUP
    except BaseException as error:  # noqa: BLE001 - still save what we have
        logger.exception("unexpected error")
        report["error"] = repr(error)
        exit_code = EXIT_SETUP
    report["exit_code"] = exit_code
    report["seconds"] = round(time.perf_counter() - started, 1)
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    path = args.reports_dir / f"earbuds-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\nReport: {path}")
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
