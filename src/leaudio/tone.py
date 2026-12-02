"""Stage 3: play a test tone (or an audio file) on LE Audio headphones.

Left earbud 440 Hz, right 660 Hz, by default beeping (300 ms on, 700 ms off).
`--continuous` gives a steady tone (dropouts are easy to hear) and `--file`
plays any audio file through ffmpeg. The earbuds must already be bonded
(`leaudio-earbuds-info`). Prints the CIS parameters the controller chose, the
send timing seen from Python, ISO link quality counters and a latency budget.

Exit codes: 0 streamed, 1 streaming failed, 2 setup problem.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import shutil
import subprocess
import sys
import time
import wave
from array import array
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import lc3

from leaudio import earbuds_info, le_audio, link, unicast
from leaudio.link import SETTINGS, SetupError, connect_bonded, load_members, parse_member  # noqa: F401
from leaudio.paths import REPORTS_DIR

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_STREAM_FAILED = 1
EXIT_SETUP = 2

FrameSource = Callable[[int, int], Sequence[float]]  # (start sample, count) -> PCM


def tone_frame(
    start_sample: int, samples: int, rate: int, frequency: float, amplitude: float,
    beep_on_ms: float | None, beep_period_ms: float,
) -> list[float]:
    """One frame of a sine tone, optionally gated into beeps with 5 ms ramps."""
    pcm = []
    ramp = rate * 0.005
    for i in range(samples):
        n = start_sample + i
        gain = amplitude
        if beep_on_ms is not None:
            position = (n * 1000.0 / rate) % beep_period_ms
            if position >= beep_on_ms:
                gain = 0.0
            else:
                into = position * rate / 1000.0
                left = (beep_on_ms - position) * rate / 1000.0
                gain *= min(1.0, into / ramp, left / ramp)
        pcm.append(gain * math.sin(2 * math.pi * frequency * n / rate))
    return pcm


def decode_audio_file(path: Path, rate: int, seconds: float) -> tuple[array, array]:
    """Decode any audio file to float32 stereo at `rate` (left, right).

    Uses ffmpeg when it is on PATH (any format, resampled); otherwise only
    16-bit PCM WAV files already at `rate` are accepted.
    """
    if shutil.which("ffmpeg"):
        result = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-t", str(seconds),
                "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "2", "-ar", str(rate), "-",
            ],
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise SetupError(
                f"ffmpeg could not decode {path}: {result.stderr.decode(errors='replace')[-300:]}"
            )
        interleaved = array("f")
        interleaved.frombytes(result.stdout[: len(result.stdout) // 8 * 8])
    else:
        with wave.open(str(path), "rb") as wav:
            if wav.getsampwidth() != 2 or wav.getframerate() != rate:
                raise SetupError(
                    f"Without ffmpeg only 16-bit WAV at {rate} Hz works "
                    f"({path}: {wav.getsampwidth() * 8} bit, {wav.getframerate()} Hz)"
                )
            channels = wav.getnchannels()
            raw = array("h")
            raw.frombytes(wav.readframes(int(seconds * rate)))
        values = array("f", (s / 32768.0 for s in raw))
        if channels == 1:
            interleaved = array("f", (v for v in values for _ in range(2)))
        else:
            interleaved = array("f")
            for i in range(0, len(values) - channels + 1, channels):
                interleaved.extend(values[i : i + 2])
    return interleaved[0::2], interleaved[1::2]


def buffer_source(samples: array, gain: float) -> FrameSource:
    def source(start: int, count: int) -> Sequence[float]:
        chunk = samples[start : start + count]
        return [max(-1.0, min(1.0, x * gain)) for x in chunk]

    return source


def tone_source(
    frequency: float, amplitude: float, rate: int, beep_on_ms: float | None, beep_period_ms: float
) -> FrameSource:
    return lambda start, count: tone_frame(
        start, count, rate, frequency, amplitude, beep_on_ms, beep_period_ms
    )


async def stream_tone(
    earbud: unicast.Earbud,
    pacer: unicast.CisPacer,
    setting: le_audio.Lc3Setting,
    frequency: float,
    amplitude: float,
    frames: int,
    beep_on_ms: float | None,
    beep_period_ms: float,
) -> dict[str, Any]:
    source = tone_source(
        frequency, amplitude, setting.sampling_frequency_hz, beep_on_ms, beep_period_ms
    )
    return await stream_frames(earbud, pacer, setting, source, frames)


async def stream_frames(
    earbud: unicast.Earbud,
    pacer: unicast.CisPacer,
    setting: le_audio.Lc3Setting,
    source: FrameSource,
    frames: int,
) -> dict[str, Any]:
    # One encoder per channel: a stereo headset's SDU carries a frame for each.
    encoders = [lc3.Encoder(setting.frame_duration_us, setting.sampling_frequency_hz, 1) for _ in earbud.sides]
    encoder = encoders[0]
    samples = encoder.get_frame_samples()
    write_times: list[float] = []
    encode_ms: list[float] = []
    sample = 0
    for _ in range(frames):
        started = time.perf_counter()
        pcm = source(sample, samples)
        frame = b"".join(e.encode(pcm, setting.octets_per_codec_frame) for e in encoders)
        encode_ms.append((time.perf_counter() - started) * 1000)
        await pacer.write(frame)
        write_times.append(time.perf_counter())
        sample += samples
    return {
        "side": earbud.side,
        "frames": frames,
        "write_intervals": unicast.interval_stats(
            write_times, setting.frame_duration_us / 1000
        ),
        "encode_ms": {
            "mean": round(sum(encode_ms) / len(encode_ms), 3),
            "max": round(max(encode_ms), 3),
        },
        "stalls": pacer.stalls,
        "lc3_delay_us": round(
            encoder.get_delay_samples() * 1_000_000 / setting.sampling_frequency_hz
        ),
    }


def latency_budget(session: unicast.Session, depth: int, lc3_delay_us: int) -> dict[str, Any]:
    frame_us = session.parameters.setting.frame_duration_us
    transport = max(
        (e.cis_link.transport_latency_c_to_p for e in session.earbuds if e.cis_link), default=0
    )
    parts = {
        "frame_us": frame_us,
        "lc3_algorithmic_delay_us": lc3_delay_us,
        "queue_up_to_us": (depth - 1) * frame_us,
        "transport_latency_us": transport,
        "presentation_delay_us": session.parameters.presentation_delay_us,
    }
    parts["total_ms"] = round(sum(parts.values()) / 1000, 1)
    return parts


def link_options(args: argparse.Namespace) -> link.LinkOptions:
    return link.LinkOptions(
        setting=SETTINGS[args.setting],
        transport=args.transport,
        state_dir=args.state_dir,
        context=args.context,
        presentation_delay_us=args.presentation_delay_us,
        retransmission_number=args.rtn or None,
        max_transport_latency_ms=args.max_transport_latency_ms or None,
    )


async def run(args: argparse.Namespace, report: dict[str, Any]) -> int:
    setting = SETTINGS[args.setting]
    rate = setting.sampling_frequency_hz
    frames = int(args.seconds * 1_000_000 / setting.frame_duration_us)
    sources: dict[str, FrameSource]
    if args.file:
        level_db = args.level_db if args.level_db is not None else -12.0
        left, right = decode_audio_file(args.file, rate, args.seconds)
        frames = min(frames, -(-len(left) // (rate * setting.frame_duration_us // 1_000_000)))
        gain = 10 ** (level_db / 20)
        sources = {"left": buffer_source(left, gain), "right": buffer_source(right, gain)}
        description = f"{args.file.name} for {len(left) / rate:.0f} s, gain {level_db} dB"
        report["file"] = {"name": args.file.name, "seconds": round(len(left) / rate, 1),
                          "gain_db": level_db}
    else:
        level_db = args.level_db if args.level_db is not None else -20.0
        amplitude = 10 ** (level_db / 20)
        beep_on = None if args.continuous else 300.0
        sources = {
            side: tone_source(hz, amplitude, rate, beep_on, 1000.0)
            for side, hz in (("left", args.left_hz), ("right", args.right_hz))
        }
        description = (f"{args.seconds:.0f} s: left {args.left_hz} Hz, right {args.right_hz} Hz"
                       f"{'' if args.continuous else ' (beeps)'}, level {level_db} dBFS")

    async with link.earbuds_session(link_options(args), report) as session:
        try:
            print(f"Playing {description}")
            stall_timeout = 4 * setting.frame_duration_us / 1_000_000
            pacers = [unicast.CisPacer(e.cis_link, args.depth, stall_timeout) for e in session.earbuds]
            results = await asyncio.gather(
                *[
                    stream_frames(e, p, setting, sources.get(e.side, sources["left"]), frames)
                    for e, p in zip(session.earbuds, pacers)
                ]
            )
            report["streams"] = results
            for e in session.earbuds:
                quality = await unicast.read_link_quality(session.device, e.cis_handle)
                for r in results:
                    if r["side"] == e.side:
                        r["link_quality"] = quality
            report["latency_budget"] = latency_budget(
                session, args.depth, results[0]["lc3_delay_us"] if results else 0
            )
            for r in results:
                w = r["write_intervals"]
                print(
                    f"  {r['side']:<5} sent {r['frames']} frames, interval mean {w.get('mean_ms')} ms "
                    f"(stdev {w.get('stdev_ms')}, p99 {w.get('p99_ms')}, max {w.get('max_ms')}, "
                    f"gaps >2x {w.get('over_2x')}), "
                    f"encode {r['encode_ms']['mean']} ms avg, stalls {r['stalls']}, "
                    f"link {r.get('link_quality')}"
                )
            budget = report["latency_budget"]
            print(
                f"Latency budget: ~{budget['total_ms']} ms = frame {budget['frame_us']} + LC3 "
                f"{budget['lc3_algorithmic_delay_us']} + queue <= {budget['queue_up_to_us']} + "
                f"transport {budget['transport_latency_us']} + presentation "
                f"{budget['presentation_delay_us']} (us)"
            )
            return EXIT_OK
        except Exception as error:
            logger.exception("streaming failed")
            report["error"] = repr(error)
            print(f"\nStreaming failed: {error!r}", file=sys.stderr)
            return EXIT_STREAM_FAILED


def add_link_arguments(parser: argparse.ArgumentParser) -> None:
    """Options shared by leaudio-tone and leaudio-play."""
    parser.add_argument("--transport", default=None,
                        help="Bumble transport (default: the present card's, e.g. usb:8087:0033)")
    parser.add_argument("--setting", choices=sorted(SETTINGS), default="48_5",
                        help="BAP LC3 setting (default 48_5: 48 kHz, 7.5 ms, 117 B)")
    parser.add_argument("--context", choices=sorted(unicast.CONTEXTS), default="media")
    # 1: one SDU interval (~7 ms) less latency than 2; clean with
    # unicast.realtime_hints (docs/FINDINGS.md, 2026-11-30).
    parser.add_argument("--depth", type=int, default=1,
                        help="SDUs kept queued per CIS (default 1; 2 = safer, ~7 ms slower)")
    parser.add_argument("--presentation-delay-us", type=int)
    # 2 / 8 ms: transport latency 5.2 ms instead of 12.7 ms with the earbuds'
    # own preference (5 / 15 ms), same loss (docs/FINDINGS.md, 2026-11-30).
    parser.add_argument("--rtn", type=int, default=2,
                        help="retransmissions (default 2; 0 = the earbuds' preference)")
    parser.add_argument("--max-transport-latency-ms", type=int, default=8,
                        help="default 8; 0 = the earbuds' preference")
    parser.add_argument("--state-dir", type=Path, default=earbuds_info.STATE_DIR)
    parser.add_argument("--reports-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("-v", "--verbose", action="store_true")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Play a test tone on LE Audio headphones.")
    add_link_arguments(parser)
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--left-hz", type=float, default=440.0)
    parser.add_argument("--right-hz", type=float, default=660.0)
    parser.add_argument("--level-db", type=float,
                        help="tone level in dBFS (default -20), or gain for --file (default -12)")
    parser.add_argument("--continuous", action="store_true",
                        help="steady tone, no beeps (dropouts are easy to hear)")
    parser.add_argument("--file", type=Path,
                        help="play an audio file instead (any format with ffmpeg on PATH)")
    return parser.parse_args(argv)


def run_main(tool: str, args: argparse.Namespace, coroutine: Callable[..., Any]) -> None:
    """Logging, asyncio.run, error handling and the JSON report, for the tools."""
    # Windows device names can be localized ("Słuchawki"); a piped stdout
    # defaults to cp1252 and would crash on them.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    report: dict[str, Any] = {
        "tool": tool,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "args": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()},
    }
    try:
        exit_code = asyncio.run(coroutine(args, report))
    except SetupError as error:
        print(f"\n{error}", file=sys.stderr)
        report["error"] = str(error)
        exit_code = EXIT_SETUP
    except KeyboardInterrupt:
        report["error"] = "interrupted"
        exit_code = EXIT_OK
    except BaseException as error:  # noqa: BLE001 - still save the report
        logger.exception("unexpected error")
        report["error"] = repr(error)
        exit_code = EXIT_SETUP
    report["exit_code"] = exit_code
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    name = tool.removeprefix("leaudio-")
    path = args.reports_dir / f"{name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\nReport: {path}")
    sys.exit(exit_code)


def main(argv: list[str] | None = None) -> None:
    run_main("leaudio-tone", parse_args(argv), run)


if __name__ == "__main__":
    main()
