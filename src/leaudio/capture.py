"""Capture Windows audio (WASAPI loopback) and cut it into LC3-sized frames.

WASAPI loopback records what a Windows output device plays, after its mute
and volume (2026-11-30: a muted output gives silence). While nothing plays,
loopback delivers no data at all, so the reader sends silence then.

Two clocks meet here: Windows' audio clock fills the ring, the radio's ISO
clock empties it (one frame per SDU interval, paced by the controller). They
drift by tens of ppm, so FrameReader keeps the ring near a target fill by
stretching or squeezing a frame by one sample (linear interpolation).
"""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from array import array
from typing import Any

from leaudio import audio_output

logger = logging.getLogger(__name__)


class StereoRing:
    """Thread-safe FIFO of interleaved float32 stereo frames."""

    def __init__(self, capacity_frames: int, clock: Any = time.perf_counter) -> None:
        self.capacity = capacity_frames
        self.clock = clock
        self._data = array("f")
        self._lock = threading.Lock()
        self.last_write = 0.0
        self.frames_written = 0
        self.overflow_frames = 0

    def write_interleaved(self, data: bytes | array, channels: int = 2) -> None:
        samples = data if isinstance(data, array) else array("f", data)
        if channels > 2:  # keep front left/right
            kept = array("f")
            for i in range(0, len(samples) - channels + 1, channels):
                kept.extend(samples[i : i + 2])
            samples = kept
        elif channels == 1:
            samples = array("f", (v for v in samples for _ in range(2)))
        with self._lock:
            self._data.extend(samples)
            excess = len(self._data) // 2 - self.capacity
            if excess > 0:
                del self._data[: excess * 2]
                self.overflow_frames += excess
            self.last_write = self.clock()
            self.frames_written += len(samples) // 2

    def available(self) -> int:
        with self._lock:
            return len(self._data) // 2

    def read(self, frames: int) -> array:
        with self._lock:
            frames = min(frames, len(self._data) // 2)
            out = self._data[: frames * 2]
            del self._data[: frames * 2]
            return out

    def discard(self, frames: int) -> int:
        with self._lock:
            frames = min(frames, len(self._data) // 2)
            del self._data[: frames * 2]
            return frames


def stretch(interleaved: array, out_frames: int) -> tuple[list[float], list[float]]:
    """Split stereo and resample `len/2` frames to `out_frames` (linear)."""
    in_frames = len(interleaved) // 2
    left = interleaved[0::2]
    right = interleaved[1::2]
    if in_frames == out_frames:
        return list(left), list(right)
    if in_frames == 0:
        return [0.0] * out_frames, [0.0] * out_frames
    if in_frames == 1 or out_frames == 1:
        return [left[0]] * out_frames, [right[0]] * out_frames
    step = (in_frames - 1) / (out_frames - 1)
    out_l: list[float] = []
    out_r: list[float] = []
    for i in range(out_frames):
        position = i * step
        j = int(position)
        if j >= in_frames - 1:
            out_l.append(left[-1])
            out_r.append(right[-1])
            continue
        frac = position - j
        out_l.append(left[j] + (left[j + 1] - left[j]) * frac)
        out_r.append(right[j] + (right[j + 1] - right[j]) * frac)
    return out_l, out_r


@dataclasses.dataclass
class ReaderStats:
    frames: int = 0
    silence_frames: int = 0  # idle or priming
    underruns: int = 0  # ran dry while audio was playing
    squeezed: int = 0  # samples removed by squeezing frames (ring too full)
    stretched: int = 0  # samples added by stretching frames (ring too empty)
    skipped_frames: int = 0  # dropped at once after a big backlog
    short_reads: int = 0  # frames stretched from a slightly short ring (late burst)
    fill_min: int = 1 << 30
    fill_max: int = 0
    fill_sum: int = 0

    def snapshot_and_reset(self, frame_ms: float, samples_per_ms: float) -> dict[str, Any]:
        frames = max(self.frames, 1)
        result = {
            "frames": self.frames,
            "silence_frames": self.silence_frames,
            "underruns": self.underruns,
            "squeezed": self.squeezed,
            "stretched": self.stretched,
            "skipped_frames": self.skipped_frames,
            "short_reads": self.short_reads,
            "fill_ms": {
                "min": round(self.fill_min / samples_per_ms, 1) if self.frames else None,
                "mean": round(self.fill_sum / frames / samples_per_ms, 1),
                "max": round(self.fill_max / samples_per_ms, 1),
            },
        }
        self.__init__()  # type: ignore[misc]
        return result


class FrameReader:
    IDLE, PRIMING, RUNNING = "idle", "priming", "running"

    def __init__(
        self,
        ring: StereoRing,
        frame_samples: int,
        target_samples: int,
        hysteresis_samples: int,
        idle_after_s: float = 0.05,
        ema_alpha: float = 0.02,
        max_correction: int = 3,
        clock: Any = time.perf_counter,
        max_shortfall: int | None = None,
    ) -> None:
        self.ring = ring
        self.frame = frame_samples
        # A ring this many samples short of a frame is stretched, not cut.
        self.max_shortfall = frame_samples // 4 if max_shortfall is None else max_shortfall
        self.target = target_samples
        self.hysteresis = hysteresis_samples
        self.idle_after_s = idle_after_s
        self.ema_alpha = ema_alpha
        self.max_correction = max_correction
        self.clock = clock
        self.state = self.IDLE
        self.ema = 0.0
        self.stats = ReaderStats()
        self.total = ReaderStats()

    def _silence(self) -> tuple[list[float], list[float]]:
        self.stats.silence_frames += 1
        self.total.silence_frames += 1
        return [0.0] * self.frame, [0.0] * self.frame

    def _count(self, name: str, amount: int = 1) -> None:
        setattr(self.stats, name, getattr(self.stats, name) + amount)
        setattr(self.total, name, getattr(self.total, name) + amount)

    def next_frame(self) -> tuple[list[float], list[float]]:
        fill = self.ring.available()
        for s in (self.stats, self.total):
            s.frames += 1
            s.fill_min = min(s.fill_min, fill)
            s.fill_max = max(s.fill_max, fill)
            s.fill_sum += fill

        if self.state != self.RUNNING:
            if fill >= self.target:
                self.state = self.RUNNING
                self.ema = float(fill)
            else:
                self.state = self.PRIMING if fill else self.IDLE
                return self._silence()

        if fill < self.frame:
            idle = self.clock() - self.ring.last_write > self.idle_after_s
            if not idle and fill >= self.frame - self.max_shortfall:
                # Windows' burst is a little late (2026-11-30: 1-2 samples
                # short once a minute). Stretching what is there is
                # inaudible; cutting to silence and priming again clicks.
                self._count("short_reads")
                self.ema += self.ema_alpha * (fill - self.ema)
                return stretch(self.ring.read(fill), self.frame)
            data = self.ring.read(fill)
            if not idle:
                self._count("underruns")
            self.state = self.IDLE if idle else self.PRIMING
            left, right = list(data[0::2]), list(data[1::2])
            pad = [0.0] * (self.frame - len(left))
            return left + pad, right + pad

        # A big backlog (e.g. after a stall): jump back to the target at once.
        if fill > self.target + 3 * self.frame:
            self._count("skipped_frames", self.ring.discard(fill - self.target))
            fill = self.ring.available()
            self.ema = float(fill)

        # Proportional correction outside the dead band: 1 sample per frame
        # near the target, up to max_correction (3 = 0.8 % at 360 samples)
        # when far off, e.g. right after audio starts with a backlog.
        self.ema += self.ema_alpha * (fill - self.ema)
        error = self.ema - self.target
        take = self.frame
        if abs(error) > self.hysteresis:
            amount = min(self.max_correction, 1 + int((abs(error) - self.hysteresis) // self.frame))
            if error > 0:
                take = self.frame + amount
                self._count("squeezed", amount)
            else:  # fill >= frame here, so a shorter read always works
                take = self.frame - amount
                self._count("stretched", amount)
        return stretch(self.ring.read(take), self.frame)


class LoopbackCapture:
    """WASAPI loopback of one Windows output device, via PyAudioWPatch."""

    def __init__(self, device: str | None, rate: int, block_frames: int = 120) -> None:
        import pyaudiowpatch as pa  # Windows only

        self._pa_module = pa
        self.pa = pa.PyAudio()
        self.rate = rate
        self.block_frames = block_frames
        self.stream = None
        self.callbacks = 0
        try:
            self.device = self._find_device(device)
        except BaseException:
            self.pa.terminate()  # stop() is never called for an object that was not made
            raise

    def _find_device(self, wanted: str | None) -> dict[str, Any]:
        loopbacks = list(self.pa.get_loopback_device_info_generator())
        if not loopbacks:
            raise RuntimeError("No WASAPI loopback devices found")
        if wanted:
            matches = [d for d in loopbacks
                       if audio_output.name_matches(wanted, d["name"].removesuffix(" [Loopback]"))]
            if not matches:
                names = ", ".join(d["name"] for d in loopbacks)
                raise RuntimeError(f"No loopback device matches {wanted!r}. Available: {names}")
            return matches[0]
        return self.pa.get_default_wasapi_loopback()

    @property
    def output_name(self) -> str:
        return self.device["name"].replace(" [Loopback]", "")

    def describe(self) -> dict[str, Any]:
        return {
            "device": self.device["name"],
            "channels": self.device["maxInputChannels"],
            "rate": self.device["defaultSampleRate"],
        }

    def start(self, ring: StereoRing, listener: Any = None) -> None:
        """Start capturing into `ring`. `listener(data, frames, channels, arrival)`
        is called for every block in the audio thread (used by leaudio-latency)."""
        pa = self._pa_module
        device_rate = int(self.device["defaultSampleRate"])
        if device_rate != self.rate:
            raise RuntimeError(
                f"{self.output_name} runs at {device_rate} Hz, the stream needs {self.rate} Hz. "
                "Set it in Windows: Sound settings > the device > Format."
            )
        channels = int(self.device["maxInputChannels"])

        def on_audio(data: bytes, frames: int, _time_info: Any, _status: int) -> tuple[None, int]:
            arrival = time.perf_counter()
            self.callbacks += 1
            ring.write_interleaved(data, channels)
            if listener is not None:
                listener(data, frames, channels, arrival)
            return (None, pa.paContinue)

        self.stream = self.pa.open(
            format=pa.paFloat32,
            channels=channels,
            rate=self.rate,
            input=True,
            input_device_index=self.device["index"],
            frames_per_buffer=self.block_frames,
            stream_callback=on_audio,
        )

    def input_latency_ms(self) -> float | None:
        try:
            return round(self.stream.get_input_latency() * 1000, 1) if self.stream else None
        except OSError:
            return None

    def stop(self) -> None:
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except OSError:
                pass
            self.stream = None
        self.pa.terminate()


def output_volume(name: str) -> dict[str, Any] | None:
    """Mute and volume of the Windows output named `name` (needs pycaw)."""
    try:
        from pycaw.pycaw import AudioUtilities
    except ImportError:
        return None
    try:
        for device in AudioUtilities.GetAllDevices():
            if device.FriendlyName and device.FriendlyName.startswith(name[:40]):
                volume = device.EndpointVolume
                return {
                    "muted": bool(volume.GetMute()),
                    "volume": round(volume.GetMasterVolumeLevelScalar(), 2),
                }
    except Exception as error:  # noqa: BLE001 - informative only
        logger.debug("reading the output volume failed: %r", error)
    return None
