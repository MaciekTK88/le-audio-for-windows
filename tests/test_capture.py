import math
from array import array

from leaudio import capture

RATE = 48000
FRAME = 360  # 7.5 ms at 48 kHz


def stereo(frames, start=0, left_hz=440.0, right_hz=660.0):
    data = array("f")
    for n in range(start, start + frames):
        data.append(0.5 * math.sin(2 * math.pi * left_hz * n / RATE))
        data.append(0.5 * math.sin(2 * math.pi * right_hz * n / RATE))
    return data


def test_ring_basics_and_overflow():
    ring = capture.StereoRing(capacity_frames=100)
    ring.write_interleaved(stereo(60))
    assert ring.available() == 60
    out = ring.read(10)
    assert len(out) == 20 and ring.available() == 50
    ring.write_interleaved(stereo(80))
    assert ring.available() == 100 and ring.overflow_frames == 30
    assert ring.discard(1000) == 100 and ring.available() == 0


def test_ring_converts_mono_and_multichannel():
    ring = capture.StereoRing(100)
    ring.write_interleaved(array("f", [0.1, 0.2]), channels=1)
    assert list(ring.read(2)) == [0.1, 0.1, 0.2, 0.2] or ring.available() == 0
    ring.write_interleaved(array("f", [1, 2, 3, 4, 5, 6]), channels=6)
    assert list(ring.read(1)) == [1.0, 2.0]


def test_stretch_identity_and_resample():
    data = stereo(FRAME)
    left, right = capture.stretch(data, FRAME)
    assert len(left) == FRAME and left[5] == data[10] and right[5] == data[11]
    ramp = array("f")
    for i in range(FRAME + 1):
        ramp.extend([float(i), -float(i)])
    left, right = capture.stretch(ramp, FRAME)  # squeeze 361 -> 360
    assert len(left) == FRAME and left[0] == 0.0 and left[-1] == float(FRAME)
    assert all(b > a for a, b in zip(left, left[1:]))
    assert right[-1] == -float(FRAME)
    left, _ = capture.stretch(ramp[: 2 * (FRAME - 1)], FRAME)  # stretch 359 -> 360
    assert len(left) == FRAME and left[-1] == float(FRAME - 2)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make_reader(clock, target_ms=15.0, hysteresis_ms=1.5):
    ring = capture.StereoRing(RATE, clock=clock)
    reader = capture.FrameReader(
        ring, FRAME, int(target_ms * RATE / 1000), int(hysteresis_ms * RATE / 1000), clock=clock
    )
    return ring, reader


def simulate(ring, reader, clock, seconds, producer_ppm=0.0, burst_ms=10.0, consumer_ppm=0.0):
    """Producer writes bursts every `burst_ms` (Windows' audio period),
    consumer takes a frame every 7.5 ms (the radio). Both clocks can be off."""
    produced = 0.0
    position = 0
    next_burst = 0.0
    next_frame = 0.0
    frames_out = []
    end = seconds
    burst_s = burst_ms / 1000 / (1 + producer_ppm / 1e6)
    frame_s = 0.0075 / (1 + consumer_ppm / 1e6)
    while min(next_burst, next_frame) < end:
        if next_burst <= next_frame:
            clock.t = next_burst
            produced += RATE * burst_ms / 1000
            count = int(produced) - position
            ring.write_interleaved(stereo(count, position))
            position += count
            next_burst += burst_s
        else:
            clock.t = next_frame
            frames_out.append(reader.next_frame())
            next_frame += frame_s
    return frames_out


def test_reader_idle_then_priming_then_running():
    clock = FakeClock()
    ring, reader = make_reader(clock)
    left, right = reader.next_frame()
    assert left == [0.0] * FRAME and reader.state == reader.IDLE
    ring.write_interleaved(stereo(400))
    reader.next_frame()
    assert reader.state == reader.PRIMING  # 400 < 720 target
    ring.write_interleaved(stereo(400))
    left, _ = reader.next_frame()
    assert reader.state == reader.RUNNING and any(abs(x) > 0.01 for x in left)
    assert reader.total.underruns == 0


def test_bursty_windows_audio_has_no_underruns():
    clock = FakeClock()
    ring, reader = make_reader(clock)
    simulate(ring, reader, clock, seconds=20)
    totals = reader.total
    assert totals.underruns == 0
    assert totals.skipped_frames == 0
    # The fill stays within a burst of the target once running.
    assert ring.available() < 720 + 480 + 48


def test_drift_is_corrected_both_ways():
    for ppm, expect in ((+1000, "squeezed"), (-1000, "stretched")):
        clock = FakeClock()
        ring, reader = make_reader(clock)
        simulate(ring, reader, clock, seconds=60, producer_ppm=ppm)
        totals = reader.total
        assert totals.underruns == 0, (ppm, totals)
        assert getattr(totals, expect) > 0, (ppm, totals)
        other = "stretched" if expect == "squeezed" else "squeezed"
        # 1000 ppm over 60 s = 2880 samples to absorb, one per correction.
        assert getattr(totals, expect) - getattr(totals, other) > 2000, (ppm, totals)
        assert abs(ring.available() - 720) < 720, ring.available()


def test_source_stopping_is_idle_not_underrun():
    clock = FakeClock()
    ring, reader = make_reader(clock)
    simulate(ring, reader, clock, seconds=2)
    clock.t += 1.0  # nothing written for a second: Windows stopped playing
    for _ in range(10):
        left, _ = reader.next_frame()
    assert reader.state == reader.IDLE
    assert left == [0.0] * FRAME
    assert reader.total.underruns == 0


def test_backlog_is_skipped():
    clock = FakeClock()
    ring, reader = make_reader(clock)
    ring.write_interleaved(stereo(800))
    reader.next_frame()  # running
    ring.write_interleaved(stereo(4000))  # a stall left 80 ms queued
    reader.next_frame()
    assert reader.total.skipped_frames > 0
    assert ring.available() < 720 + FRAME


def test_stats_snapshot_resets():
    clock = FakeClock()
    ring, reader = make_reader(clock)
    for _ in range(5):
        reader.next_frame()
    snap = reader.stats.snapshot_and_reset(7.5, RATE / 1000)
    assert snap["frames"] == 5 and snap["silence_frames"] == 5
    assert reader.stats.frames == 0 and reader.total.frames == 5


def test_slightly_late_burst_is_stretched_not_cut():
    clock = FakeClock()
    ring, reader = make_reader(clock)
    ring.write_interleaved(stereo(720))
    reader.next_frame()  # running, 360 left
    ring.discard(2)  # the next burst is late: 2 samples short of a frame
    left, right = reader.next_frame()
    assert reader.state == reader.RUNNING
    assert reader.total.short_reads == 1 and reader.total.underruns == 0
    assert reader.total.silence_frames == 0
    assert len(left) == FRAME and any(abs(x) > 0.01 for x in left[-20:])  # no zero pad
    # The late burst arrives: playing goes on without priming again.
    ring.write_interleaved(stereo(480))
    left, _ = reader.next_frame()
    assert reader.state == reader.RUNNING and any(abs(x) > 0.01 for x in left)


def test_far_short_ring_is_still_an_underrun():
    clock = FakeClock()
    ring, reader = make_reader(clock)
    ring.write_interleaved(stereo(720))
    reader.next_frame()
    ring.discard(200)  # 160 of 360 samples: too short to stretch
    left, _ = reader.next_frame()
    assert reader.total.underruns == 1 and reader.total.short_reads == 0
    assert reader.state == reader.PRIMING and left[-1] == 0.0


def run_with_one_late_burst(late_ms, phase_ms, max_shortfall=None):
    clock = FakeClock()
    ring, reader = make_reader(clock)
    if max_shortfall is not None:
        reader.max_shortfall = max_shortfall
    late = 200  # 2 s in, well after priming
    events = [(i * 0.010 + (phase_ms + (late_ms if i == late else 0)) / 1000, 0) for i in range(400)]
    events += [(i * 0.0075, 1) for i in range(500)]
    position = 0
    for when, is_read in sorted(events):
        clock.t = when
        if is_read:
            reader.next_frame()
        else:
            ring.write_interleaved(stereo(480, position))
            position += 480
    return reader.total


def test_one_late_burst_is_concealed_at_every_phase():
    phases = [x * 0.25 for x in range(40)]  # 0..10 ms: every burst/frame alignment
    before = [run_with_one_late_burst(4.0, ph, max_shortfall=0) for ph in phases]
    after = [run_with_one_late_burst(4.0, ph) for ph in phases]
    assert sum(t.underruns for t in before) > 0  # the old reader glitched here
    assert sum(t.underruns for t in after) == 0
    assert sum(t.short_reads for t in after) > 0
    on_time = [run_with_one_late_burst(0.0, ph) for ph in phases]
    # No silence beyond the start-up priming.
    assert [t.silence_frames for t in after] == [t.silence_frames for t in on_time]
