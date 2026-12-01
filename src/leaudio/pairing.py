"""Pair new LE Audio headphones from the tray.

    scan (LE Audio advertisers, list for the user) -> the user picks one ->
    connect, pair (LE Secure Connections, Just Works), check it has an LC3
    sink -> if it is one of a set (CSIS), find and pair the other members by
    their RSI -> disconnect -> headphones.add()

The pieces come from earbuds_info (stage 2), which did this for the AZ100
from the command line.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any, Callable

from bumble.device import Connection, Device

from leaudio import earbuds_info, le_audio
from leaudio.headphones import Headphones

logger = logging.getLogger(__name__)

MEMBER_SCAN_S = 20.0


@dataclasses.dataclass
class Found:
    address: str
    name: str
    rssi: int
    in_set: bool  # advertises an RSI: one earbud of a set


@dataclasses.dataclass
class PairingState:
    phase: str = "idle"  # idle, scanning, pairing, done, failed
    message: str = ""
    found: list[Found] = dataclasses.field(default_factory=list)
    result: Headphones | None = None


class Pairing:
    def __init__(self, device: Device, on_change: Callable[[PairingState], None] | None = None) -> None:
        self.device = device
        self.on_change = on_change
        self.state = PairingState()
        self.candidates: dict[str, earbuds_info.Candidate] = {}

    def _update(self, **changes: Any) -> None:
        self.state = dataclasses.replace(self.state, **changes)
        if self.on_change is not None:
            self.on_change(self.state)

    def _on_advertisement(self, advertisement: Any) -> None:
        info = earbuds_info.describe_ad(advertisement.data.ad_structures)
        if not earbuds_info.is_candidate(info) or not advertisement.is_connectable:
            return
        key = str(advertisement.address)
        candidate = self.candidates.setdefault(key, earbuds_info.Candidate(advertisement.address))
        candidate.merge(info, advertisement.rssi, advertisement.is_connectable)
        found = sorted(
            (Found(k, c.info.get("name") or "LE Audio device", c.rssi, "rsi" in c.info)
             for k, c in self.candidates.items() if c.connectable),
            key=lambda f: -f.rssi,
        )
        if found != self.state.found:
            self._update(found=found)

    async def scan(self, until: asyncio.Event) -> None:
        """List LE Audio devices in pairing range until `until` is set."""
        self._update(phase="scanning", message="Looking for headphones in pairing mode...")
        self.device.on(self.device.EVENT_ADVERTISEMENT, self._on_advertisement)
        await self.device.start_scanning(active=True, filter_duplicates=False)
        try:
            await until.wait()
        finally:
            await self.device.stop_scanning()
            self.device.remove_listener(self.device.EVENT_ADVERTISEMENT, self._on_advertisement)

    async def pair(self, address: str) -> Headphones:
        candidate = self.candidates.get(address)
        if candidate is None:
            raise LookupError(f"{address} is no longer in the list")
        name = candidate.info.get("name") or "LE Audio headphones"
        connections: list[Connection] = []
        try:
            self._update(phase="pairing", message=f"Pairing {name}...")
            first, sirk, set_size = await self._pair_one(candidate, connections)
            members = [first]
            if sirk and set_size > 1:
                self._update(message=f"Looking for the other earbud of {name}...")
                for other in await self._find_members(sirk, set_size - 1, {address}):
                    self._update(message=f"Pairing the other earbud of {name}...")
                    member, _, _ = await self._pair_one(other, connections)
                    if member not in members:
                        members.append(member)
                if len(members) < set_size:
                    logger.warning("%s: found %d of %d set members", name, len(members), set_size)
            result = Headphones(name=name, members=members, sirk=sirk.hex() if sirk else None)
            self._update(phase="done", result=result,
                         message=f"Paired {name}" + (f" ({len(members)} earbuds)" if len(members) > 1 else ""))
            return result
        except Exception as error:
            self._update(phase="failed", message=f"Pairing failed: {error}")
            raise
        finally:
            for connection in connections:
                try:
                    await asyncio.wait_for(connection.disconnect(), 5)
                except Exception:  # noqa: BLE001 - already gone
                    pass

    async def _pair_one(self, candidate: earbuds_info.Candidate,
                        connections: list[Connection]) -> tuple[str, bytes | None, int]:
        entry: dict[str, Any] = {}
        connection, how = await earbuds_info.connect_and_secure(self.device, candidate, entry)
        connections.append(connection)
        logger.info("%s: %s", candidate.address, how)
        report, sirk = await earbuds_info.read_earbud(connection, probe=False)
        if not usable_sink(report):
            raise ValueError("this device has no LE Audio (LC3) audio output")
        size = report.get("csis", {}).get("coordinated_set_size")
        return str(connection.peer_address), sirk, size if isinstance(size, int) else 1

    async def _find_members(self, sirk: bytes, wanted: int, skip: set[str]) -> list[earbuds_info.Candidate]:
        def is_member(c: earbuds_info.Candidate) -> bool:
            rsi = c.info.get("rsi")
            return (str(c.address) not in skip and c.connectable and rsi is not None
                    and le_audio.rsi_matches(sirk, bytes.fromhex(rsi)))

        members = [c for c in self.candidates.values() if is_member(c)]
        if len(members) < wanted:
            more = await earbuds_info.scan(self.device, MEMBER_SCAN_S,
                                           stop_when=lambda c: is_member(c))
            members += [c for c in more.values() if is_member(c) and c not in members]
        return members[:wanted]


def usable_sink(report: dict[str, Any]) -> bool:
    """Has an audio stream endpoint (ASCS) and at least one LC3 sink record."""
    if not report.get("ascs") or report.get("ascs", {}).get("present") is False:
        return False
    records = report.get("pacs", {}).get("sink_pac")
    if not isinstance(records, list):
        return False
    return any(r.get("codec") == "LC3" or r.get("codec_id") == 6 for r in records if isinstance(r, dict))
