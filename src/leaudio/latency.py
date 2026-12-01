"""Measure the real end-to-end latency acoustically (task 8).

Runs the same pipeline as leaudio-play and, at the same time, plays a click
(5 ms, 2 kHz) every --interval seconds into the captured Windows output and
records a microphone held against an earbud. Each click is timestamped at
four points, all on QueryPerformanceCounter (time.perf_counter and PortAudio
share it):

  A  handed to Windows (our output stream, like a game would),
  B  arrived in our loopback capture,
  C  its LC3 frame was handed to the controller,
  D  heard by the microphone.

Stream sample times come from block arrival times regressed over the whole
run (t(n) = t0 + n/rate, t0 from the least delayed block), because
PortAudio's WASAPI adc/dac times are not usable (input_buffer_adc_time is
8-15 ms ahead of the callback, 2026-11-30). D includes the microphone's own
capture delay; "total" subtracts the input latency PortAudio reports for the
microphone, "total_upper" does not.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import threading
import time
from bisect import bisect_left
from typing import Any

import numpy as np

from leaudio import capture, link, play, tone
from leaudio.link import SETTINGS

CLICK_HZ = 2000.0
CLICK_MS = 5.0
CLICK_LEVEL = 0.5


def click_waveform(rate: int) -> np.ndarray:
    n = int(rate * CLICK_MS / 1000)
    t = np.arange(n) / rate
    ramp = int(rate * 0.0005)
    envelope = np.ones(n)
    envelope[:ramp] = np.linspace(0.0, 1.0, ramp)
    envelope[-ramp:] = np.linspace(1.0, 0.0, ramp)
    return (CLICK_LEVEL * envelope * np.sin(2 * math.pi * CLICK_HZ * t)).astype(np.float32)


class Timeline:
    """Sample index -> perf_counter time for one audio stream: t(n) = t0 + n/rate.

    `t0` is taken from the least delayed block, so callback jitter drops out.
    For capture streams it still includes the device's fixed capture delay.
    """

    def __init__(self, rate: int) -> None:
        self.rate = rate
        self.t0 = math.inf
        self.blocks = 0

    def add_block(self, sample_index: int, arrival: float) -> None:
        self.t0 = min(self.t0, arrival - sample_index / self.rate)
        self.blocks += 1

    def time(self, sample_index: float) -> float:
        return self.t0 + sample_index / self.rate


class OnsetDetector:
    """Onsets of a digital click in a mono stream (threshold + refractory time)."""

    def __init__(self, rate: int, threshold: float, refractory_s: float = 0.2) -> None:
        self.rate = rate
        self.threshold = threshold
        self.refractory = int(refractory_s * rate)
        self.position = 0
        self.last = -(10**12)
        self.onsets: list[int] = []

    def feed(self, samples: np.ndarray) -> list[int]:
        found = []
        for index in np.flatnonzero(np.abs(samples) > self.threshold):
            absolute = self.position + int(index)
            if absolute - self.last > self.refractory:
                self.onsets.append(absolute)
                found.append(absolute)
                self.last = absolute
        self.position += len(samples)
        return found


class ClickPlayer:
    """Plays silence with a click every `interval_s` into a Windows output."""

    def __init__(self, pa_instance: Any, pa_module: Any, device: dict[str, Any], rate: int,
                 clicks: int, interval_s: float, lead_s: float = 1.5) -> None:
        self.pa = pa_instance
        self.pa_module = pa_module
        self.device = device
        self.rate = rate
        self.wave = click_waveform(rate)
        self.positions = [int((lead_s + k * interval_s) * rate) for k in range(clicks)]
        self.timeline = Timeline(rate)
        self.position = 0
        self.stream = None
        self.channels = min(2, int(device["maxOutputChannels"]))

    def _render(self, start: int, frames: int) -> np.ndarray:
        out = np.zeros(frames, dtype=np.float32)
        end = start + frames
        for p in self.positions:
            if p + len(self.wave) <= start or p >= end:
                continue
            lo = max(start, p)
            hi = min(end, p + len(self.wave))
            out[lo - start : hi - start] = self.wave[lo - p : hi - p]
        return out

    def start(self) -> None:
        pa = self.pa_module

        def on_play(_data: Any, frames: int, _time_info: Any, _status: int) -> tuple[bytes, int]:
            self.timeline.add_block(self.position, time.perf_counter())
            mono = self._render(self.position, frames)
            self.position += frames
            return (np.repeat(mono, self.channels).tobytes(), pa.paContinue)

        self.stream = self.pa.open(
            format=pa.paFloat32, channels=self.channels, rate=self.rate, output=True,
            output_device_index=self.device["index"], frames_per_buffer=120,
            stream_callback=on_play,
        )

    def click_times(self) -> list[float]:
        return [self.timeline.time(p) for p in self.positions]

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop_stream()
            self.stream.close()
            self.stream = None


class MicRecorder:
    def __init__(self, pa_instance: Any, pa_module: Any, device: dict[str, Any], rate: int) -> None:
        self.pa = pa_instance
        self.pa_module = pa_module
        self.device = device
        self.rate = rate
        self.timeline = Timeline(rate)
        self.blocks: list[np.ndarray] = []
        self.position = 0
        self.stream = None
        self.latency_s = 0.0
        self._lock = threading.Lock()

    def start(self) -> None:
        pa = self.pa_module

        def on_audio(data: bytes, frames: int, _time_info: Any, _status: int) -> tuple[None, int]:
            arrival = time.perf_counter()
            with self._lock:
                self.blocks.append(np.frombuffer(data, dtype=np.float32).copy())
                self.position += frames
                self.timeline.add_block(self.position, arrival)
            return (None, pa.paContinue)

        self.stream = self.pa.open(
            format=pa.paFloat32, channels=1, rate=self.rate, input=True,
            input_device_index=self.device["index"], frames_per_buffer=120,
            stream_callback=on_audio,
        )
        self.latency_s = self.stream.get_input_latency()

    async def wait_for_data(self, timeout_s: float = 2.0) -> None:
        """Raise SetupError if the microphone delivers nothing (seen 2026-11-30:
        the webcam mic stream was open and "active" but never called back)."""
        import asyncio

        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            if self.position:
                return
            await asyncio.sleep(0.05)
        raise link.SetupError(
            f"{self.device['name']} delivers no audio. Unplug and replug the webcam (or "
            "disable and enable the microphone in Windows Sound settings), then retry."
        )

    def signal(self) -> np.ndarray:
        with self._lock:
            return np.concatenate(self.blocks) if self.blocks else np.zeros(0, np.float32)

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop_stream()
            self.stream.close()
            self.stream = None


def find_device(pa_instance: Any, pa_module: Any, name: str, *, output: bool) -> dict[str, Any]:
    wasapi = pa_instance.get_host_api_info_by_type(pa_module.paWASAPI)["index"]
    for i in range(pa_instance.get_device_count()):
        d = pa_instance.get_device_info_by_index(i)
        if d["hostApi"] != wasapi or d.get("isLoopbackDevice"):
            continue
        channels = d["maxOutputChannels"] if output else d["maxInputChannels"]
        if channels and name.lower() in d["name"].lower():
            return d
    kind = "output" if output else "input"
    raise link.SetupError(f"No WASAPI {kind} device matching {name!r}")


def first_in(times: list[float], lo: float, hi: float) -> float | None:
    i = bisect_left(times, lo)
    return times[i] if i < len(times) and times[i] <= hi else None


def matched_filter(signal: np.ndarray, rate: int) -> np.ndarray:
    """Envelope of the correlation with the click: index i = click starting at i.

    Correlating with the exact 2 kHz burst suppresses broadband room noise
    (a plain level threshold "heard" clicks in an empty room, 2026-11-30).
    """
    template = click_waveform(rate).astype(np.float64)
    n = len(signal) + len(template) - 1
    size = 1 << (n - 1).bit_length()
    spectrum = np.fft.rfft(signal.astype(np.float64), size) * np.conj(np.fft.rfft(template, size))
    correlation = np.fft.irfft(spectrum, size)[: len(signal)]
    # Smooth over one 2 kHz period so the envelope does not follow the carrier.
    period = max(1, int(rate / CLICK_HZ))
    return np.convolve(np.abs(correlation), np.ones(period) / period, mode="same")


def mic_onsets(
    signal: np.ndarray, timeline: Timeline, click_times: list[float],
    window_s: tuple[float, float] = (0.01, 0.5), min_snr: float = 15.0,
    min_level: float = 2e-3,
) -> list[float | None]:
    """For each click, the time the microphone hears it start (or None).

    The Logitech webcam mic gates its noise to near digital silence (RMS
    about 2.5e-5, matched-filter envelope median about 1e-9, stray peaks
    3e-5 on 2026-11-30), so a threshold relative to the noise alone is
    meaningless: `min_level` is an absolute floor. A click held against the
    mic gives an envelope of about 30 x its amplitude.
    """
    if len(signal) == 0:
        return [None] * len(click_times)
    rate = timeline.rate
    envelope = matched_filter(signal, rate)
    windows: list[tuple[int, int] | None] = []
    peaks: list[float] = []
    for a in click_times:
        i0 = max(int((a + window_s[0] - timeline.t0) * rate), 0)
        i1 = min(int((a + window_s[1] - timeline.t0) * rate), len(envelope))
        if i1 - i0 < 2:
            windows.append(None)
            continue
        windows.append((i0, i1))
        peaks.append(float(envelope[i0:i1].max()))
    threshold = min_level
    # The room before the first click (the lead time) tells how loud noise
    # gets around 2 kHz; a click against the microphone must beat its peak.
    lead_end = int((min(click_times) - 0.05 - timeline.t0) * rate) if click_times else 0
    if lead_end > rate // 4:
        threshold = max(threshold, 3.0 * float(envelope[:lead_end].max()))
    # And it must be about as loud as the other clicks. (A rule based on the
    # 90th percentile of the whole recording threw away clear clicks when the
    # earbud added steady background, 2026-11-30.)
    if peaks:
        threshold = max(threshold, 0.3 * float(np.median(peaks)))
    found: list[float | None] = []
    for window in windows:
        if window is None:
            found.append(None)
            continue
        segment = envelope[window[0] : window[1]]
        peak_index = int(np.argmax(segment))
        if segment[peak_index] < threshold:
            found.append(None)
            continue
        found.append(timeline.time(window[0] + peak_index))
    return found


def mic_diagnostics(
    signal: np.ndarray, timeline: Timeline, click_times: list[float],
    window_s: tuple[float, float] = (0.01, 0.5),
) -> dict[str, Any]:
    """Peak matched-filter level per click window vs the noise before the clicks."""
    if len(signal) == 0 or not click_times:
        return {}
    rate = timeline.rate
    envelope = matched_filter(signal, rate)
    lead_end = int((min(click_times) - 0.05 - timeline.t0) * rate)
    peaks = []
    for a in click_times:
        i0 = max(int((a + window_s[0] - timeline.t0) * rate), 0)
        i1 = min(int((a + window_s[1] - timeline.t0) * rate), len(envelope))
        peaks.append(float(envelope[i0:i1].max()) if i1 > i0 else 0.0)
    return {
        "lead_noise_peak": float(envelope[:lead_end].max()) if lead_end > 0 else None,
        "click_window_peaks": [float(f"{p:.3g}") for p in peaks],
        "signal_rms": float(np.sqrt(np.mean(signal.astype(np.float64) ** 2))),
    }


def save_wav(path: Any, signal: np.ndarray, rate: int) -> None:
    """Keep the microphone recording (16-bit mono) to re-analyze a run later."""
    import wave

    pcm = (np.clip(signal, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm.tobytes())


def keep_recording(args: argparse.Namespace, report: dict[str, Any], signal: np.ndarray,
                   rate: int) -> None:
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    path = args.reports_dir / f"latency-mic-{time.strftime('%Y%m%d-%H%M%S')}.wav"
    save_wav(path, signal, rate)
    report["mic_recording"] = str(path)


def summarize(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    ms = [v * 1000 for v in values]
    return {
        "median_ms": round(statistics.median(ms), 1),
        "min_ms": round(min(ms), 1),
        "max_ms": round(max(ms), 1),
        "stdev_ms": round(statistics.pstdev(ms), 1),
        "count": len(ms),
    }


def analyze(
    a_times: list[float], b_times: list[float], c_times: list[float],
    d_times: list[float | None], mic_latency_s: float, outlier_s: float = 0.010,
) -> dict[str, Any]:
    rows = []
    for a, d in zip(a_times, d_times):
        b = first_in(b_times, a - 0.005, a + 0.3)
        c = first_in(c_times, b if b is not None else a, a + 0.4)
        rows.append({"a": a, "b": b, "c": c, "d": d})
    parts: dict[str, list[float]] = {
        "windows_and_loopback": [], "our_buffer_and_send": [],
        "radio_earbud_and_mic": [], "total_upper": [], "total": [],
    }
    # The real delay is nearly constant from click to click; a detection far
    # from the median is room noise, not the click (noisy room, 2026-11-30).
    heard = [r["d"] - r["a"] for r in rows if r["d"] is not None]
    outliers = 0
    if len(heard) >= 3:
        middle = statistics.median(heard)
        for r in rows:
            if r["d"] is not None and abs((r["d"] - r["a"]) - middle) > outlier_s:
                r["d"] = None
                outliers += 1
    for r in rows:
        a, b, c, d = r["a"], r["b"], r["c"], r["d"]
        if b is not None:
            parts["windows_and_loopback"].append(b - a)
        if b is not None and c is not None:
            parts["our_buffer_and_send"].append(c - b)
        if c is not None and d is not None:
            parts["radio_earbud_and_mic"].append(d - c)
        if d is not None:
            parts["total_upper"].append(d - a)
            parts["total"].append(d - a - mic_latency_s)
    return {
        "clicks": len(rows),
        "heard": sum(1 for r in rows if r["d"] is not None),
        "rejected_outliers": outliers,
        "mic_input_latency_ms": round(mic_latency_s * 1000, 1),
        "parts": {k: summarize(v) for k, v in parts.items()},
        "per_click_ms": [
            {k: (round((r[k] - r["a"]) * 1000, 1) if r[k] is not None else None) for k in "bcd"}
            for r in rows
        ],
    }


async def run_reference(args: argparse.Namespace, report: dict[str, Any]) -> int:
    """Clicks straight into a wired output (no Bluetooth, no card): the same
    microphone and analysis give the reference to compare the earbuds with."""
    import asyncio

    import pyaudiowpatch as pa

    rate = 48000
    instance = pa.PyAudio()
    try:
        out_device = find_device(instance, pa, args.device, output=True)
        mic_device = find_device(instance, pa, args.mic, output=False)
        if int(out_device["defaultSampleRate"]) != rate:
            raise link.SetupError(f"{out_device['name']} runs at {out_device['defaultSampleRate']} Hz; "
                                  "set it to 48000 Hz in Windows Sound settings")
        volume = capture.output_volume(out_device["name"].split(" (")[0])
        report["setup"] = {"output": out_device["name"], "mic": mic_device["name"],
                           "output_volume": volume, "reference": True}
        print(f"Reference clicks into: {out_device['name']} (volume {volume})\n"
              f"Microphone:            {mic_device['name']}")
        if volume and (volume["muted"] or volume["volume"] == 0):
            raise link.SetupError(f"{out_device['name']} is muted or at 0: unmute it first.")
        clicker = ClickPlayer(instance, pa, out_device, rate, args.clicks, args.interval)
        mic = MicRecorder(instance, pa, mic_device, rate)
        mic.start()
        try:
            await mic.wait_for_data()
        except link.SetupError:
            mic.stop()
            raise
        clicker.start()
        print(f"Measuring: {args.clicks} clicks, one every {args.interval} s. Keep the "
              "headphone/speaker against the microphone and the room quiet.")
        try:
            await asyncio.sleep(1.5 + args.clicks * args.interval + 1.0)
        finally:
            clicker.stop()
            mic.stop()
        a_times = clicker.click_times()
        signal = mic.signal()
        keep_recording(args, report, signal, rate)
        d_times = mic_onsets(signal, mic.timeline, a_times)
        result = analyze(a_times, [], [], d_times, mic.latency_s)
        result["mic"] = mic_diagnostics(signal, mic.timeline, a_times)
    finally:
        instance.terminate()
    report["measurement"] = result
    print_result(result, None)
    return tone.EXIT_OK if result["heard"] else tone.EXIT_STREAM_FAILED


def parse_sweep(text: str | None) -> list[tuple[float, int]]:
    """"15:2,10:1" -> [(15.0, 2), (10.0, 1)] (jitter buffer ms : queue depth)."""
    if not text:
        return []
    steps = []
    for item in text.split(","):
        buffer_ms, _, depth = item.strip().partition(":")
        steps.append((float(buffer_ms), int(depth or 2)))
    return steps


class Sweep:
    """Switches jitter buffer target and queue depth live, one step per segment."""

    def __init__(self, steps: list[tuple[float, int]], segment_s: float, rate: int,
                 device: Any, handles: list[int]) -> None:
        self.steps = steps
        self.segment_s = segment_s
        self.rate = rate
        self.device = device
        self.handles = handles
        self.started: float | None = None
        self.index = -1
        self.segments: list[dict[str, Any]] = []

    async def _quality(self) -> dict[int, dict[str, Any]]:
        from leaudio import unicast

        return {h: await unicast.read_link_quality(self.device, h) for h in self.handles}

    async def on_tick(self, now: float, reader: capture.FrameReader, pacers: list[Any]) -> None:
        if self.started is None:
            self.started = now
        index = min(int((now - self.started) / self.segment_s), len(self.steps) - 1)
        if index == self.index:
            return
        await self._close_segment(now, reader)
        self.index = index
        buffer_ms, depth = self.steps[index]
        reader.target = int(buffer_ms * self.rate / 1000)
        for pacer in pacers:
            pacer.depth = depth
        self.segments.append({"buffer_ms": buffer_ms, "depth": depth, "start": now,
                              "quality_start": await self._quality()})
        print(f"  step {index + 1}/{len(self.steps)}: jitter buffer {buffer_ms} ms, "
              f"queue depth {depth}")

    async def _close_segment(self, now: float, reader: capture.FrameReader) -> None:
        if not self.segments:
            reader.stats.snapshot_and_reset(1, 1)
            return
        segment = self.segments[-1]
        if "end" in segment:
            return
        segment["end"] = now
        segment["health"] = reader.stats.snapshot_and_reset(7.5, self.rate / 1000)
        end_quality = await self._quality()
        segment["flushed"] = {
            h: end_quality[h].get("tx_flushed_packets", 0)
            - segment["quality_start"][h].get("tx_flushed_packets", 0)
            for h in self.handles
        }

    async def finish(self, now: float, reader: capture.FrameReader) -> None:
        await self._close_segment(now, reader)


def segment_results(
    sweep: Sweep, a_times: list[float], b_times: list[float], c_times: list[float],
    d_times: list[float | None], mic_latency_s: float, send_times: list[float],
    settle_s: float = 2.5,
) -> list[dict[str, Any]]:
    from leaudio import unicast

    results = []
    for segment in sweep.segments:
        lo, hi = segment["start"] + settle_s, segment.get("end", math.inf)
        picked = [i for i, a in enumerate(a_times) if lo <= a < hi - 0.4]
        analysis = analyze([a_times[i] for i in picked], b_times, c_times,
                           [d_times[i] for i in picked], mic_latency_s)
        sends = [s for s in send_times if segment["start"] <= s < hi]
        results.append({
            "buffer_ms": segment["buffer_ms"], "depth": segment["depth"],
            "clicks": analysis["clicks"], "heard": analysis["heard"],
            "parts": analysis["parts"], "health": segment.get("health"),
            "flushed": segment.get("flushed"),
            "send_intervals": unicast.interval_stats(sends, 7.5),
        })
    return results


def print_segments(results: list[dict[str, Any]]) -> None:
    print("\nSweep (clicks in the first 2.5 s of each step are skipped):")
    print("  buffer depth |  B->C ms | A->D ms incl. mic | underruns stretched squeezed "
          "| gaps>2x | flushed")
    for r in results:
        parts, health = r["parts"], r.get("health") or {}
        bc = parts.get("our_buffer_and_send") or {}
        ad = parts.get("total_upper") or {}
        gaps = (r.get("send_intervals") or {}).get("over_2x")
        print(f"  {r['buffer_ms']:6.1f} {r['depth']:5d} | {bc.get('median_ms', '-')!s:>8} | "
              f"{ad.get('median_ms', '-')!s:>8} (n={ad.get('count', 0)}) | "
              f"{health.get('underruns', '-')!s:>9} {health.get('stretched', '-')!s:>9} "
              f"{health.get('squeezed', '-')!s:>8} | {gaps!s:>7} | {r.get('flushed')}")


async def run(args: argparse.Namespace, report: dict[str, Any]) -> int:
    if args.reference:
        return await run_reference(args, report)
    setting = SETTINGS[args.setting]
    rate = setting.sampling_frequency_hz
    if rate != 48000:
        raise link.SetupError("leaudio-latency needs a 48 kHz setting (the Windows devices run at 48 kHz)")
    frame_samples = rate * setting.frame_duration_us // 1_000_000
    try:
        source = capture.LoopbackCapture(args.device, rate, block_frames=args.block)
    except RuntimeError as error:
        raise link.SetupError(str(error)) from error
    pa_module, pa_instance = source._pa_module, source.pa  # noqa: SLF001 - one PortAudio
    out_device = find_device(pa_instance, pa_module, source.output_name[:30], output=True)
    mic_device = None if args.no_mic else find_device(pa_instance, pa_module, args.mic, output=False)
    volume = capture.output_volume(source.output_name)
    report["setup"] = {
        "output": out_device["name"], "loopback": source.device["name"],
        "mic": mic_device["name"] if mic_device else None, "output_volume": volume,
    }
    print(f"Clicks into: {out_device['name']}\n"
          f"Microphone:  {mic_device['name'] if mic_device else '(none, --no-mic)'}")
    steps = parse_sweep(args.sweep)
    if steps:
        args.clicks = int((len(steps) * args.segment_seconds) / args.interval)
        args.stats_every = 1e9  # the sweep reads the reader's statistics itself
    if volume and (volume["muted"] or volume["volume"] == 0):
        raise link.SetupError(f"{source.output_name} is muted or at 0: unmute it first.")

    clicker = ClickPlayer(pa_instance, pa_module, out_device, rate, args.clicks, args.interval)
    mic = MicRecorder(pa_instance, pa_module, mic_device, rate) if mic_device else None
    send_times: list[float] = []
    loop_detector = OnsetDetector(rate, threshold=0.01)
    loop_timeline = Timeline(rate)
    frame_times: list[float] = []
    frame_detector = OnsetDetector(rate, threshold=0.01)
    loop_position = [0]

    def on_loopback(data: bytes, frames: int, channels: int, arrival: float) -> None:
        samples = np.frombuffer(data, dtype=np.float32)[::channels]
        loop_detector.feed(samples)
        loop_position[0] += frames
        loop_timeline.add_block(loop_position[0], arrival)

    def on_frame(left: list[float], _right: list[float], sent_at: float) -> None:
        send_times.append(sent_at)
        for onset in frame_detector.feed(np.asarray(left, dtype=np.float32)):
            index_in_frame = onset - (frame_detector.position - len(left))
            frame_times.append(sent_at + index_in_frame / rate)

    ring = capture.StereoRing(capacity_frames=rate)
    reader = capture.FrameReader(
        ring, frame_samples,
        target_samples=int(args.buffer_ms * rate / 1000),
        hysteresis_samples=int(args.hysteresis_ms * rate / 1000),
    )
    args.seconds = (1.5 + len(steps) * args.segment_seconds if steps
                    else 1.5 + args.clicks * args.interval + 1.0)
    started: list[Any] = []
    sweep: Sweep | None = None
    try:
        async with link.earbuds_session(tone.link_options(args), report) as session:
            if mic is not None:
                mic.start()
                started.append(mic)
                await mic.wait_for_data()
            source.start(ring, listener=on_loopback)
            started.append(source)
            clicker.start()
            started.append(clicker)
            if steps:
                sweep = Sweep(steps, args.segment_seconds, rate, session.device,
                              [e.cis_handle for e in session.earbuds])
            print(f"Measuring: {args.clicks} clicks, one every {args.interval} s."
                  + (" Keep the earbud against the microphone and the room quiet." if mic else ""))
            await play.stream_live(session, reader, args, report, source, on_frame=on_frame,
                                   on_tick=sweep.on_tick if sweep else None)
            if sweep is not None:
                await sweep.finish(time.perf_counter(), reader)
            report["latency_budget"] = play.latency_budget(session, args)
    finally:
        for part in (clicker, mic):
            if part is not None and part in started:
                part.stop()
        source.stop()

    a_times = clicker.click_times()
    b_times = [loop_timeline.time(n) for n in loop_detector.onsets]
    c_times = sorted(frame_times)
    if mic is not None:
        signal = mic.signal()
        keep_recording(args, report, signal, rate)
        d_times = mic_onsets(signal, mic.timeline, a_times)
        mic_latency = mic.latency_s
    else:
        signal, d_times, mic_latency = None, [None] * len(a_times), 0.0
    result = analyze(a_times, b_times, c_times, d_times, mic_latency)
    if mic is not None:
        result["mic"] = mic_diagnostics(signal, mic.timeline, a_times)
    report["measurement"] = result
    if sweep is not None:
        report["sweep"] = segment_results(sweep, a_times, b_times, c_times, d_times,
                                          mic_latency, send_times)
        print_segments(report["sweep"])
    else:
        print_result(result, report.get("latency_budget"))
    if mic is None:
        return tone.EXIT_OK
    return tone.EXIT_OK if result["heard"] else tone.EXIT_STREAM_FAILED


def print_result(result: dict[str, Any], budget: dict[str, Any] | None) -> None:
    parts = result["parts"]
    print(f"\nHeard {result['heard']} of {result['clicks']} clicks, "
          f"{result['rejected_outliers']} detections rejected as noise "
          f"(microphone input latency {result['mic_input_latency_ms']} ms reported).")
    labels = {
        "windows_and_loopback": "A->B Windows engine + loopback",
        "our_buffer_and_send": "B->C jitter buffer + encode",
        "radio_earbud_and_mic": "C->D radio + earbud + mic",
        "total_upper": "A->D total incl. mic delay",
        "total": "A->D total (mic delay removed)",
    }
    for key, label in labels.items():
        s = parts.get(key)
        if s:
            print(f"  {label:<34} median {s['median_ms']:6.1f} ms  "
                  f"(min {s['min_ms']}, max {s['max_ms']}, stdev {s['stdev_ms']}, n={s['count']})")
        else:
            print(f"  {label:<34} -")
    if budget:
        print(f"  (computed budget for B->ear: ~{budget['total_ms']} ms)")
    mic = result.get("mic") or {}
    if mic:
        peaks = sorted(mic.get("click_window_peaks", []))
        print(f"  mic: noise before clicks {mic.get('lead_noise_peak'):.3g}, click windows "
              f"min {peaks[0]:.3g} / median {peaks[len(peaks) // 2]:.3g} / max {peaks[-1]:.3g} "
              f"(a click must beat 3x the noise and 2e-3), rms {mic.get('signal_rms'):.2g}")
    if not result["heard"]:
        print("No click heard: hold the earbud's speaker right against the microphone, "
              "raise the Windows volume of the output, and keep other sounds off.", file=sys.stderr)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Measure end-to-end latency with a microphone.")
    tone.add_link_arguments(parser)
    parser.add_argument("--device", default="Realtek Digital Output",
                        help="Windows output that we capture (clicks are played into it)")
    parser.add_argument("--mic", default="Logitech", help="microphone (part of its name)")
    parser.add_argument("--no-mic", action="store_true",
                        help="no microphone: measure A->B, B->C and stream health only")
    parser.add_argument("--sweep", help='live steps "buffer_ms:depth,...", e.g. "15:2,10:2,8:1"')
    parser.add_argument("--segment-seconds", type=float, default=12.0)
    parser.add_argument("--reference", action="store_true",
                        help="no Bluetooth: click into a wired --device to calibrate the mic")
    parser.add_argument("--clicks", type=int, default=20)
    parser.add_argument("--interval", type=float, default=0.8, help="seconds between clicks")
    parser.add_argument("--buffer-ms", type=float, default=15.0)
    parser.add_argument("--hysteresis-ms", type=float, default=1.5)
    parser.add_argument("--block", type=int, default=120)
    parser.add_argument("--gain-db", type=float, default=0.0)
    parser.add_argument("--stats-every", type=float, default=5.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    tone.run_main("leaudio-latency", parse_args(argv), run)


if __name__ == "__main__":
    main()
