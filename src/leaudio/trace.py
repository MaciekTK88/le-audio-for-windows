"""Find which hop makes a send late (`leaudio-play --trace`).

With queue depth 1 the next SDU goes to the card only after the previous
one's Number Of Completed Packets (NOCP) event, so the loop runs:

  our send -> USB OUT transfer done (libusb thread) -> the controller sends it
  at the CIS event -> NOCP arrives (libusb thread) -> Bumble handles it in
  the asyncio loop ("flow") -> our next send.

2026-11-30: every send gap of the 3-minute music run lasted 18.0 ms
(+-0.1 ms), so one hop is late by a fixed amount. The tracer timestamps each
hop; `explain` compares the hops of every gap with the normal intervals.
"""

from __future__ import annotations

import bisect
import statistics
import time
from typing import Any

from bumble import hci

NOCP_EVENT = 0x13
HOPS = ("usb_out", "controller", "loop", "ours")


class CompletionTracer:
    """Timestamps along the completion path. Hooks Bumble's USB transport."""

    def __init__(self, transport: Any, pacers: list[Any], clock: Any = time.perf_counter) -> None:
        self.clock = clock
        self.sends: list[float] = []
        self.out_done: list[float] = []  # USB OUT transfers completed (libusb thread)
        self.nocp: list[float] = []  # NOCP events off the wire (libusb thread)
        self.flow: list[float] = []  # completions handled by Bumble (asyncio loop)
        source = getattr(transport, "source", None)
        sink = getattr(transport, "sink", None)
        # Both are looked up on the instance at call time, so wrapping works.
        if source is not None and hasattr(source, "queue_packet"):
            original_queue = source.queue_packet

            def queue_packet(packet_type: int, data: bytes) -> None:
                if packet_type == hci.HCI_EVENT_PACKET and len(data) and data[0] == NOCP_EVENT:
                    self.nocp.append(clock())
                original_queue(packet_type, data)

            source.queue_packet = queue_packet
        if sink is not None and hasattr(sink, "transfer_callback"):
            original_out = sink.transfer_callback

            def transfer_callback(transfer: Any) -> None:
                self.out_done.append(clock())
                original_out(transfer)

            sink.transfer_callback = transfer_callback
        self._queues = list({id(p.queue): p.queue for p in pacers}.values())
        self._on_flow = lambda: self.flow.append(clock())
        for queue in self._queues:
            queue.on("flow", self._on_flow)

    def close(self) -> None:
        """Stop listening to the ISO queue (it outlives the stream)."""
        for queue in self._queues:
            queue.remove_listener("flow", self._on_flow)
        self._queues = []

    def sent(self, at: float) -> None:
        self.sends.append(at)

    def explain(self, frame_ms: float, factor: float = 1.5, limit: int = 60) -> dict[str, Any]:
        return explain(self.sends, self.out_done, self.nocp, self.flow, frame_ms, factor, limit)


def _offsets(times: list[float], lo: float, hi: float) -> list[float]:
    i = bisect.bisect_right(times, lo)
    j = bisect.bisect_right(times, hi)
    return [(t - lo) * 1000 for t in times[i:j]]


def _hops(gap_ms: float, out: list[float], nocp: list[float], flow: list[float]) -> dict[str, float] | None:
    """Split one send interval into hops, in ms (None if a hop left no trace)."""
    if not (nocp and flow):
        return None
    out_end = max((o for o in out if o <= nocp[-1]), default=None)  # last SDU on the USB bus
    if out_end is None:
        return None
    return {
        "usb_out": out_end,
        "controller": nocp[-1] - out_end,
        "loop": flow[-1] - nocp[-1],
        "ours": gap_ms - flow[-1],
    }


def explain(
    sends: list[float],
    out_done: list[float],
    nocp: list[float],
    flow: list[float],
    frame_ms: float,
    factor: float = 1.5,
    limit: int = 60,
) -> dict[str, Any]:
    """Per send gap (> factor x frame): the hop durations next to the normal
    medians, and which hop was late."""
    out_done, nocp, flow = sorted(out_done), sorted(nocp), sorted(flow)
    normal: dict[str, list[float]] = {hop: [] for hop in HOPS}
    gaps: list[dict[str, Any]] = []
    start = sends[0] if sends else 0.0
    for s0, s1 in zip(sends, sends[1:]):
        gap_ms = (s1 - s0) * 1000
        hops = _hops(gap_ms, _offsets(out_done, s0, s1), _offsets(nocp, s0, s1), _offsets(flow, s0, s1))
        if gap_ms > factor * frame_ms:
            gaps.append({"at_s": round(s0 - start, 3), "gap_ms": round(gap_ms, 2), "hops": hops,
                         "nocp_events": len(_offsets(nocp, s0, s1))})
        elif hops is not None:
            for hop in HOPS:
                normal[hop].append(hops[hop])
    medians = {hop: round(statistics.median(v), 2) for hop, v in normal.items() if v}
    late_counts: dict[str, int] = {}
    for gap in gaps:
        hops = gap["hops"]
        if hops is None or not medians:
            gap["late"] = "unknown"
        else:
            gap["late"] = max(HOPS, key=lambda hop: hops[hop] - medians.get(hop, 0.0))
            gap["hops"] = {hop: round(v, 2) for hop, v in hops.items()}
        late_counts[gap["late"]] = late_counts.get(gap["late"], 0) + 1
    return {
        "sends": len(sends),
        "normal_median_ms": medians,
        "gaps": len(gaps),
        "late_hop_counts": late_counts,
        "gap_list": gaps[:limit],
    }


def print_explanation(result: dict[str, Any]) -> None:
    print(f"\nTrace: {result['gaps']} send gaps over {result['sends']} sends; "
          f"normal hops (median ms) {result['normal_median_ms']}")
    print(f"  late hop per gap: {result['late_hop_counts']}")
    for gap in result["gap_list"][:15]:
        print(f"  {gap['at_s']:8.3f} s  gap {gap['gap_ms']:6.2f} ms  late: {gap['late']:<10} "
              f"{gap['hops']}  NOCP events {gap['nocp_events']}")
