"""A small ASCS client (Audio Stream Control Service, client side).

Bumble's AudioStreamControlServiceProxy only exposes the characteristics; this
class drives the ASE state machine: Config Codec, Config QoS, Enable, Disable,
Release, and waiting for a given ASE state.
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections.abc import Awaitable
from typing import Any

from bumble import gatt, hci
from bumble.device import Peer
from bumble.profiles import ascs

from leaudio import le_audio

TARGET_LATENCY_LOW = 0x01
TARGET_PHY_2M = 0x02
PHY_2M_BIT = 0x02


async def _timed(awaitable: Awaitable[Any], seconds: float, what: str) -> Any:
    try:
        return await asyncio.wait_for(awaitable, seconds)
    except asyncio.TimeoutError:
        raise TimeoutError(f"timed out after {seconds:.0f} s while {what}") from None


def streaming_contexts_metadata(contexts: int, ccids: tuple[int, ...] = ()) -> bytes:
    """Metadata LTVs: Streaming_Audio_Contexts (Assigned Numbers 6.12.6.2) and,
    with `ccids`, the CCID_List (6.12.6.5) naming the content control service
    (our GMCS) that controls this stream."""
    metadata = bytes([3, 0x02]) + contexts.to_bytes(2, "little")
    if ccids:
        metadata += bytes([1 + len(ccids), 0x05, *ccids])
    return metadata


class AseClient:
    def __init__(self, peer: Peer) -> None:
        services = peer.get_services_by_uuid(gatt.GATT_AUDIO_STREAM_CONTROL_SERVICE)
        if not services:
            raise LookupError("no ASCS")
        self.service = services[0]
        self.control_point = self.service.get_characteristics_by_uuid(
            gatt.GATT_ASE_CONTROL_POINT_CHARACTERISTIC
        )[0]
        self.sink_chars = self.service.get_characteristics_by_uuid(
            gatt.GATT_SINK_ASE_CHARACTERISTIC
        )
        self.source_chars = self.service.get_characteristics_by_uuid(
            gatt.GATT_SOURCE_ASE_CHARACTERISTIC
        )
        self.ase_chars: dict[int, Any] = {}
        self.sink_ase_ids: list[int] = []
        self.source_ase_ids: list[int] = []
        self.cp_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.ase_queues: dict[int, asyncio.Queue[bytes]] = {}
        self.history: list[tuple[float, int, str]] = []  # (time, ase_id, state)

    async def start(self) -> dict[str, Any]:
        """Subscribe to the control point and every ASE; return their states."""
        states: dict[str, Any] = {"sink": [], "source": []}
        await _timed(
            self.control_point.subscribe(lambda value: self.cp_queue.put_nowait(bytes(value))),
            10,
            "subscribing to the ASE control point",
        )
        for direction, chars, ids in (
            ("sink", self.sink_chars, self.sink_ase_ids),
            ("source", self.source_chars, self.source_ase_ids),
        ):
            for characteristic in chars:
                raw = bytes(await _timed(characteristic.read_value(), 10, "reading an ASE"))
                state = le_audio.ase_state(raw)
                states[direction].append(state)
                ase_id = state.get("ase_id")
                if ase_id is None:
                    continue
                ids.append(ase_id)
                self.ase_chars[ase_id] = characteristic
                queue: asyncio.Queue[bytes] = asyncio.Queue()
                self.ase_queues[ase_id] = queue
                await _timed(
                    characteristic.subscribe(functools.partial(self._on_ase, ase_id, queue)),
                    10,
                    f"subscribing to ASE {ase_id}",
                )
        return states

    def _on_ase(self, ase_id: int, queue: asyncio.Queue[bytes], value: bytes) -> None:
        value = bytes(value)
        if len(value) >= 2:
            self.history.append(
                (time.perf_counter(), ase_id, le_audio.ASE_STATES.get(value[1], str(value[1])))
            )
        queue.put_nowait(value)

    @staticmethod
    def _drain(queue: asyncio.Queue[bytes]) -> None:
        while not queue.empty():
            queue.get_nowait()

    async def read_state(self, ase_id: int) -> dict[str, Any]:
        # A notification may be cut at ATT_MTU - 3, so read the whole value.
        raw = bytes(await _timed(self.ase_chars[ase_id].read_value(), 10, "reading an ASE"))
        return le_audio.ase_state(raw)

    async def wait_state(self, ase_id: int, wanted: str, timeout: float = 5.0) -> dict[str, Any]:
        """Wait until the ASE reports `wanted` (checks the current value first)."""
        deadline = time.perf_counter() + timeout
        state = await self.read_state(ase_id)
        while state.get("state") != wanted:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise TimeoutError(
                    f"ASE {ase_id} is {state.get('state')}, expected {wanted}"
                )
            try:
                await asyncio.wait_for(self.ase_queues[ase_id].get(), remaining)
            except asyncio.TimeoutError:
                pass
            state = await self.read_state(ase_id)
        return state

    async def _operate(
        self, operation: ascs.ASE_Operation, ase_id: int, expect: str | None = None
    ) -> dict[str, Any]:
        self._drain(self.cp_queue)
        self._drain(self.ase_queues[ase_id])
        await _timed(
            self.control_point.write_value(bytes(operation), with_response=True),
            10,
            f"writing {operation.name}",
        )
        response = le_audio.ase_control_point_response(
            await _timed(self.cp_queue.get(), 5, f"waiting for the {operation.name} response")
        )
        codes = [r for r in response.get("responses", []) if r["ase_id"] == ase_id]
        code = codes[0]["code"] if codes else "no_response_for_ase"
        result: dict[str, Any] = {"response": code}
        if codes and codes[0]["reason"]:
            result["reason"] = codes[0]["reason"]
        if code == "success":
            if expect is not None:
                result["state"] = await self.wait_state(ase_id, expect)
            else:
                try:
                    await _timed(self.ase_queues[ase_id].get(), 5, "waiting for the ASE state")
                except TimeoutError:
                    result["note"] = "no ASE notification; state read instead"
                result["state"] = await self.read_state(ase_id)
        return result

    async def config_codec(
        self,
        ase_id: int,
        setting: le_audio.Lc3Setting,
        allocation: int,
        target_latency: int = TARGET_LATENCY_LOW,
    ) -> dict[str, Any]:
        operation = ascs.ASE_Config_Codec(
            ase_id=[ase_id],
            target_latency=[target_latency],
            target_phy=[TARGET_PHY_2M],
            codec_id=[hci.CodingFormat(hci.CodecID.LC3)],
            codec_specific_configuration=[le_audio.codec_config_for(setting, allocation)],
        )
        return await self._operate(operation, ase_id, "CODEC_CONFIGURED")

    async def config_qos(
        self,
        ase_id: int,
        cig_id: int,
        cis_id: int,
        sdu_interval_us: int,
        max_sdu: int,
        retransmission_number: int,
        max_transport_latency_ms: int,
        presentation_delay_us: int,
        framing: int = 0,
        phy: int = PHY_2M_BIT,
    ) -> dict[str, Any]:
        operation = ascs.ASE_Config_QOS(
            ase_id=[ase_id],
            cig_id=[cig_id],
            cis_id=[cis_id],
            sdu_interval=[sdu_interval_us],
            framing=[framing],
            phy=[phy],
            max_sdu=[max_sdu],
            retransmission_number=[retransmission_number],
            max_transport_latency=[max_transport_latency_ms],
            presentation_delay=[presentation_delay_us],
        )
        return await self._operate(operation, ase_id, "QOS_CONFIGURED")

    async def enable(self, ase_id: int, metadata: bytes) -> dict[str, Any]:
        return await self._operate(
            ascs.ASE_Enable(ase_id=[ase_id], metadata=[metadata]), ase_id, "ENABLING"
        )

    async def disable(self, ase_id: int) -> dict[str, Any]:
        # A Sink ASE goes straight back to QoS Configured on Disable.
        return await self._operate(ascs.ASE_Disable(ase_id=[ase_id]), ase_id)

    async def release(self, ase_id: int) -> dict[str, Any]:
        return await self._operate(ascs.ASE_Release(ase_id=[ase_id]), ase_id)
