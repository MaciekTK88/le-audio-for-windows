"""Stage 4: play Windows audio on LE Audio headphones (both earbuds of a set).

Captures a Windows output device with WASAPI loopback (default: the Windows
default output; pick one with --device), keeps a small jitter buffer that
follows the radio clock (capture.FrameReader), encodes LC3 and sends one SDU
per earbud per interval. Runs until Ctrl+C (or --seconds).

The captured output must not be muted: loopback records after mute and
volume. "Realtek Digital Output" (S/PDIF) works well when nothing is plugged
into it: Windows' volume slider then sets the earbud volume.

Exit codes: 0 played (or stopped with Ctrl+C), 1 streaming failed, 2 setup.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from typing import Any

import lc3

from leaudio import capture, link, tone, trace, unicast
from leaudio.link import SETTINGS

logger = logging.getLogger(__name__)


async def stream_live(
    session: unicast.Session,
    reader: capture.FrameReader,
    args: argparse.Namespace,
    report: dict[str, Any],
    capture_device: capture.LoopbackCapture | None = None,
    on_frame: Any = None,
    on_tick: Any = None,
    stop: asyncio.Event | None = None,
) -> None:
    """Send one stereo frame per SDU interval until the deadline (or `stop`).

    `on_frame(left, right, sent_at)` is called after each frame is handed to
    the controller (used by leaudio-latency to timestamp clicks), and
    `on_tick(now, reader, pacers)` before each frame (to change the buffer
    target or queue depth live). With one earbud it gets a mono mix.
    `args.keep_periods` (optional) caps the periods kept in the report, for
    the long-running tray app.
    """
    setting = session.parameters.setting
    rate = setting.sampling_frequency_hz
    frame_ms = setting.frame_duration_us / 1000
    # The reader's frames may come at a higher rate than the LC3 stream's
    # (48 kHz from Windows for headphones that take 16-32 kHz): liblc3
    # downsamples them itself. Its frame size says which rate it is.
    pcm_rate = reader.frame * 1_000_000 // setting.frame_duration_us
    gain = 10 ** (args.gain_db / 20)
    earbuds = session.earbuds
    stall_timeout = 4 * setting.frame_duration_us / 1_000_000
    grace_ms = getattr(args, "cis_grace_ms", 0.0)
    # One LC3 encoder per channel; a stereo headset's SDU carries two frames.
    encoders = [[lc3.Encoder(setting.frame_duration_us, rate, 1,
                             input_sample_rate_hz=pcm_rate if pcm_rate != rate else None)
                 for _ in e.sides] for e in earbuds]
    sides = [e.sides for e in earbuds]
    started = time.perf_counter()
    deadline = started + args.seconds if args.seconds else None
    periods: list[dict[str, Any]] = []
    report["periods"] = periods  # filled as we go, kept if stopped with Ctrl+C
    send_times: list[float] = []
    background: set[asyncio.Future[Any]] = set()
    keep_periods = getattr(args, "keep_periods", None)
    # A lone earbud of a set (the other is in the case) gets both channels mixed.
    mono = len(earbuds) == 1 and earbuds[0].sides != ["left", "right"]
    # An earbud put back into its case drops its CIS about a second before its
    # ACL link; sending on meanwhile only made Bumble warn every 30 ms ("no ISO
    # link for connection handle"), so the stream ends with the first CIS gone.
    lost: list[str] = []
    lost_reasons: list[int] = []

    def cis_lost(side: str) -> Any:
        def on_disconnection(reason: int) -> None:
            lost.append(side)
            lost_reasons.append(int(reason))
            logger.info("CIS to the %s earbud gone (reason 0x%02x): ending the stream", side, reason)
        return on_disconnection

    # Everything below is undone in `finally`, however far the set-up got:
    # the realtime hints (HIGH priority, frozen GC) and the listeners on
    # Bumble's ISO queue and CISes, which outlive the stream in the tray.
    pacers: list[unicast.CisPacer] = []
    group: unicast.CigPacer | None = None
    tracer: trace.CompletionTracer | None = None
    sync: SyncWatch | None = None
    sync_task: asyncio.Future[Any] | None = None
    watched: list[tuple[Any, Any]] = []
    usb_boost = unicast.UsbThreadBoost.of(getattr(session, "transport", None))
    usb_registered = usb_boost.registered  # one boost serves every stream of the card session
    try:
        report["realtime"] = unicast.realtime_hints()
        usb_boost.start()
        logger.info("realtime hints: %s", report["realtime"])
        for earbud in earbuds:
            pacers.append(unicast.CisPacer(earbud.cis_link, args.depth, stall_timeout))
        group = unicast.CigPacer(pacers, stall_timeout, grace_ms / 1000 if grace_ms else None)
        if getattr(args, "trace", False):
            tracer = trace.CompletionTracer(session.transport, pacers)
        if len(earbuds) == 2:
            sync = SyncWatch(session, frame_ms)
            sync_task = asyncio.ensure_future(sync.run())
            background.add(sync_task)
        next_stats = started + args.stats_every
        period_start = started
        late_done = [0 for _ in pacers]
        skipped_done = [0 for _ in pacers]
        stalls_done = 0
        for earbud in earbuds:
            if earbud.cis_link is not None:
                watched.append((earbud.cis_link, cis_lost(earbud.side)))
                earbud.cis_link.on(earbud.cis_link.EVENT_DISCONNECTION, watched[-1][1])
        while (deadline is None or time.perf_counter() < deadline) and not (
            stop is not None and stop.is_set()
        ) and not lost:
            if on_tick is not None:
                await on_tick(time.perf_counter(), reader, pacers)
            behind = await group.wait_room()
            if lost or (stop is not None and stop.is_set()):
                break  # a disconnection can itself free up the queue
            if sync is not None:
                sync.observe_queue(group.one_frame_late)
            left, right = reader.next_frame()
            channels = {"left": left, "right": right}
            if mono or any("mono" in s for s in sides):
                channels["mono"] = [(a + b) * 0.5 for a, b in zip(left, right)]
                if mono:
                    channels["left"] = channels["right"] = channels["mono"]
            # Finish both encodes before handing either SDU to the radio.
            # Otherwise a slow second encode can split a pair across events.
            sdus = []
            for channel_encoders, endpoint_sides in zip(encoders, sides):
                frames = []
                for encoder, side in zip(channel_encoders, endpoint_sides):
                    pcm = channels[side]
                    if gain != 1.0:
                        pcm = [max(-1.0, min(1.0, x * gain)) for x in pcm]
                    frames.append(encoder.encode(pcm, setting.octets_per_codec_frame))  # keeps LC3 state
                sdus.append(b"".join(frames))
            for index, (pacer, sdu) in enumerate(zip(pacers, sdus)):
                if sync is not None and sync.take_skip(index):
                    continue  # this CIS has a frame too many queued: let it drain
                if index in behind:
                    if sync is not None:
                        sync.note_skip(index)  # its sequence numbers fall behind by one
                    continue  # far behind in a loss burst: do not hold up the other earbud
                pacer.send(sdu)
            sent_at = time.perf_counter()
            send_times.append(sent_at)
            if tracer is not None:
                tracer.sent(sent_at)
            if on_frame is not None:
                on_frame(left, right, sent_at)

            now = time.perf_counter()
            if now >= next_stats:
                next_stats = now + args.stats_every
                period = reader.stats.snapshot_and_reset(frame_ms, pcm_rate / 1000)
                period["t_s"] = round(now - started, 1)
                period["send_intervals"] = unicast.interval_stats(send_times, frame_ms)
                del send_times[:-1]
                period["stalls"] = group.stalls - stalls_done  # per period, like the rest
                stalls_done = group.stalls
                period["late_sends"] = [n - done for n, done in zip(group.late_sends, late_done)]
                late_done = list(group.late_sends)
                period["skipped_sends"] = [n - done for n, done in zip(group.skipped, skipped_done)]
                skipped_done = list(group.skipped)
                period["missed_slots"] = missed_slots(now - period_start, period["frames"], frame_ms)
                if sync is not None:
                    period["sync"] = sync.snapshot()
                period_start = now
                if capture_device is not None:
                    period["capture_callbacks"] = capture_device.callbacks
                periods.append(period)
                if keep_periods and len(periods) > keep_periods:
                    del periods[0]
                # The link-quality HCI query must not hold up the next frame.
                task = asyncio.ensure_future(_finish_period(period, session))
                background.add(task)
                task.add_done_callback(background.discard)
    finally:
        unicast.end_realtime_hints()  # the tray goes on idling in this process
        usb_boost.stop()
        if usb_boost.context is not None:
            report.setdefault("realtime", {})["usb_thread_mmcss"] = usb_boost.registered > usb_registered
        for link, handler in watched:
            link.remove_listener(link.EVENT_DISCONNECTION, handler)
        if tracer is not None:
            tracer.close()
        if group is not None:
            group.close()
        for pacer in pacers:
            pacer.close()
        if lost:
            report["cis_lost"] = lost
            report["cis_reasons"] = lost_reasons
        if sync_task is not None:
            sync_task.cancel()
        if sync is not None:
            report["sync"] = sync.snapshot()
        report["totals"] = reader.total.snapshot_and_reset(frame_ms, pcm_rate / 1000)
        report["totals"]["missed_slots"] = missed_slots(
            time.perf_counter() - started, report["totals"]["frames"], frame_ms)
        # Statistics only, and the in-step check was cancelled just above:
        # their errors and that CancelledError are results here, not ours to
        # raise (a raised one ended every two-earbud stream as a failure).
        # Our own cancellation still cancels this gather and goes up.
        await asyncio.gather(*background, return_exceptions=True)
        if tracer is not None:
            report["trace"] = tracer.explain(frame_ms)
            trace.print_explanation(report["trace"])


class SyncWatch:
    """Keeps the two earbuds playing in step.

    Periodically it asks the controller which SDU each CIS sent last and
    when (LE Read ISO TX Sync). If one CIS sends every frame a whole ISO
    interval later than the other twice in a row, it has an SDU too many
    queued, and every sound reaches that ear 7.5 ms late: an echo between
    the ears, heard as heavy reverb (2026-11-30). Skipping that CIS's next
    write drains the extra SDU without a gap (the queued one fills the slot).
    """

    def __init__(self, session: unicast.Session, frame_ms: float, every_s: float = 0.25) -> None:
        self.session = session
        self.handles = [e.cis_handle for e in session.earbuds]
        self.interval_us = int(round(frame_ms * 1000))
        self.every_s = every_s
        self.skipped = [0, 0]  # writes skipped so far, per CIS
        self.pending_skips = [0, 0]
        self.realigns = 0
        self.offset_us: int | None = None
        self.worst_us = 0
        self._suspect = 0
        self._previous: tuple[int, int] | None = None
        self._late: int | None = None
        self._streak = 0
        self._baseline: tuple[int, int, int] | None = None
        self._confirmed = False
        self._reported_stale = False
        self.max_streak = 0

    def observe_queue(self, late: int | None) -> None:
        """Check the backlog at the same point in every stereo send round.

        A late completion alone often means a lost packet. Only drain a
        persistent extra SDU after checking the radio counters, and only
        if it is still queued when we are about to write.
        """
        if late is None or late != self._late or self.offset_us is not None:
            self._late = late
            self._streak = 0
            self._baseline = None
            self._confirmed = False
        if late is None or self.offset_us is not None:
            return
        self._streak += 1
        self.max_streak = max(self.max_streak, self._streak)
        if self._confirmed:
            logger.info("CIS %d one frame behind for %d rounds without new losses, draining one frame",
                        self.handles[late], self._streak)
            self.pending_skips[late] = 1
            self.realigns += 1
            self._late = None

    async def check_backlog(self) -> None:
        """Fallback when the controller returns frozen or missing TX Sync data."""
        late = self._late
        if late is None or self._streak < 12:
            return
        streak = self._streak
        quality = await unicast.read_link_quality(self.session.device, self.handles[late])
        if self._late != late or self._streak < streak:
            return  # recovered during the query
        if "tx_unacked_packets" not in quality or "tx_flushed_packets" not in quality:
            self._baseline = None
            return
        losses = quality["tx_unacked_packets"], quality["tx_flushed_packets"]
        if self._baseline is None or self._baseline[:2] != losses:
            self._baseline = (*losses, self._streak)
        elif self._streak - self._baseline[2] >= 12:
            self._confirmed = True

    def take_skip(self, index: int) -> bool:
        if self.pending_skips[index] > 0:
            self.pending_skips[index] -= 1
            self.skipped[index] += 1
            return True
        return False

    def note_skip(self, index: int) -> None:
        """A write left out for another reason (CigPacer, an earbud far
        behind): counted like ours, so the offset stays right."""
        self.skipped[index] += 1
        self._suspect = 0

    def check(self, a: tuple[int, int] | None, b: tuple[int, int] | None) -> None:
        if any(self.pending_skips):
            return  # a correction is still on its way
        if a is None or b is None:
            self._suspect = 0
            self.offset_us = None
            return
        sequences = a[0], b[0]
        previous = self._previous
        self._previous = sequences
        if previous is not None and any(
            not 0 < (new - old) % 0x10000 < 0x8000 for new, old in zip(sequences, previous)
        ):
            # A stalled CIS can report the same last SDU on successive reads.
            self._suspect = 0
            self.offset_us = None
            return
        offset = unicast.stream_offset_us(a, b, self.interval_us, self.skipped[0], self.skipped[1])
        self.offset_us = offset
        self.worst_us = max(self.worst_us, abs(offset))
        frames = round(offset / self.interval_us)
        # A stale timestamp or reset counter must never mute an ear for
        # hundreds of frames. A real queue imbalance is only a few SDUs.
        if abs(frames) > 5 or abs(offset - frames * self.interval_us) > self.interval_us // 4:
            self._suspect = 0
            return
        if frames == 0 or frames != self._suspect:
            self._suspect = frames
            return
        # Two fresh readings agree on both direction and size. Drain one
        # frame and measure again before making another correction.
        lagging = 0 if frames > 0 else 1
        self.pending_skips[lagging] = 1
        self.realigns += 1
        self._suspect = 0
        logger.info("earbuds out of step by %d us: skipping one write on CIS %d",
                    offset, self.handles[lagging])

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.every_s)
            skipped = self.skipped.copy()
            a = await unicast.read_tx_sync(self.session.device, self.handles[0])
            b = await unicast.read_tx_sync(self.session.device, self.handles[1])
            if self.skipped == skipped:
                self.check(a, b)
                if self.offset_us is None:
                    if not self._reported_stale:
                        logger.info("No fresh ISO TX Sync readings (%s, %s), checking stereo queues", a, b)
                        self._reported_stale = True
                    await self.check_backlog()

    def snapshot(self) -> dict[str, Any]:
        result = {"offset_us": self.offset_us, "worst_us": self.worst_us, "realigns": self.realigns,
                  "max_queue_streak": self.max_streak}
        self.worst_us = 0
        self.max_streak = 0
        return result


def missed_slots(elapsed_s: float, frames: int, frame_ms: float) -> int:
    """ISO events that went out without our SDU (each one a 7.5 ms dropout).

    Sending is paced by the radio, one SDU per event, so a shortfall of sends
    against elapsed time counts the events we missed (+-1 at the edges).
    """
    return round(elapsed_s * 1000 / frame_ms) - frames


async def _finish_period(period: dict[str, Any], session: unicast.Session) -> None:
    period["link"] = {
        e.side: await unicast.read_link_quality(session.device, e.cis_handle)
        for e in session.earbuds
    }
    print_period(period)


def print_period(period: dict[str, Any]) -> None:
    fill = period["fill_ms"]
    send = period.get("send_intervals", {})
    flushed = {side: q.get("tx_flushed_packets") for side, q in period["link"].items()}
    unacked = {side: q.get("tx_unacked_packets") for side, q in period["link"].items()}
    sync = period.get("sync")
    timing = "single stream"
    if sync:
        timing = (f"L-R offset {sync['offset_us']} us (worst {sync['worst_us']})"
                  if sync["offset_us"] is not None else "L-R offset unavailable")
        timing += f", longest queue imbalance {sync['max_queue_streak']} frames, realigned {sync['realigns']}"
    print(
        f"[{period['t_s']:6.1f} s] buffer {fill['min']}/{fill['mean']}/{fill['max']} ms "
        f"(min/mean/max), silence {period['silence_frames']}, underruns {period['underruns']}, "
        f"squeezed {period['squeezed']}, stretched {period['stretched']}, "
        f"skipped {period['skipped_frames']}, short reads {period['short_reads']}, "
        f"missed slots ~{period.get('missed_slots')}, late sends {period.get('late_sends')}, "
        f"skipped sends {period.get('skipped_sends')}, stalls {period.get('stalls')}, "
        f"send gaps >2x {send.get('over_2x')} (longest {send.get('max_ms')} ms), unacked so far {unacked}, "
        f"{timing}, "
        f"flushed so far {flushed}"
    )


async def run(args: argparse.Namespace, report: dict[str, Any]) -> int:
    setting = SETTINGS[args.setting]
    rate = setting.sampling_frequency_hz
    frame_samples = rate * setting.frame_duration_us // 1_000_000
    try:
        source = capture.LoopbackCapture(args.device, rate, block_frames=args.block)
    except RuntimeError as error:
        raise link.SetupError(str(error)) from error
    report["capture"] = source.describe()
    volume = capture.output_volume(source.output_name)
    report["capture"]["output_volume"] = volume
    print(f"Capturing: {source.output_name} (loopback, {int(source.device['defaultSampleRate'])} Hz)")
    if volume and (volume["muted"] or volume["volume"] == 0):
        print(
            f"WARNING: {source.output_name} is muted or at volume 0. Loopback records after "
            "the volume, so the earbuds will be silent. Unmute it and raise its volume.",
            file=sys.stderr,
        )
    from leaudio import audio_output

    warning = audio_output.effects_warning(source.output_name)
    if warning:
        print(f"WARNING: {warning}", file=sys.stderr)
    ring = capture.StereoRing(capacity_frames=rate)  # 1 s
    reader = capture.FrameReader(
        ring,
        frame_samples,
        target_samples=int(args.buffer_ms * rate / 1000),
        hysteresis_samples=int(args.hysteresis_ms * rate / 1000),
    )
    try:
        async with link.earbuds_session(tone.link_options(args), report) as session:
            source.start(ring)
            report["capture"]["input_latency_ms"] = source.input_latency_ms()
            print(
                f"Streaming Windows audio (jitter buffer {args.buffer_ms} ms). "
                f"{'Ctrl+C to stop.' if not args.seconds else f'{args.seconds:.0f} s.'}"
            )
            try:
                await stream_live(session, reader, args, report, source)
            except asyncio.CancelledError:
                report["stopped"] = "cancelled"
                raise
            finally:
                source.stop()
                source = None
                report["latency_budget"] = latency_budget(session, args)
                budget = report["latency_budget"]
                print(f"Latency budget after capture: ~{budget['total_ms']} ms "
                      f"(+ Windows audio engine, not included)")
    finally:
        if source is not None:
            source.stop()
    return tone.EXIT_OK


def latency_budget(session: unicast.Session, args: argparse.Namespace) -> dict[str, Any]:
    budget = tone.latency_budget(session, args.depth, 4000)
    budget["jitter_buffer_us"] = int(args.buffer_ms * 1000)
    budget["total_ms"] = round(budget["total_ms"] + args.buffer_ms, 1)
    return budget


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Play Windows audio on LE Audio headphones.")
    tone.add_link_arguments(parser)
    parser.add_argument("--device", help="output device to capture (part of its name); "
                        "default: Windows default output")
    parser.add_argument("--seconds", type=float, default=0.0, help="0 = until Ctrl+C")
    parser.add_argument("--buffer-ms", type=float, default=15.0,
                        help="jitter buffer target (Windows delivers ~10 ms bursts)")
    parser.add_argument("--hysteresis-ms", type=float, default=1.5)
    parser.add_argument("--block", type=int, default=120, help="capture block, samples")
    parser.add_argument("--gain-db", type=float, default=0.0)
    parser.add_argument("--stats-every", type=float, default=5.0, help="seconds")
    parser.add_argument("--cis-grace-ms", type=float, default=1.5,
                        help="once one earbud's completion is in, wait this long for the "
                             "other's, then send anyway (0 = always wait)")
    parser.add_argument("--trace", action="store_true",
                        help="timestamp the completion path and explain each send gap")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    tone.run_main("leaudio-play", parse_args(argv), run)


if __name__ == "__main__":
    main()
