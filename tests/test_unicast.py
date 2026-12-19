import asyncio
import sys
import time
import types

import lc3
import pytest
from bumble import hci
from bumble.device import Peer
from bumble.profiles import bap
from bumble.profiles.ascs import AudioStreamControlService
from bumble.profiles.pacs import PacRecord, PublishedAudioCapabilitiesService
from bumble.testing.test_utils import Devices, TwoDevices

from leaudio import earbuds_info, le_audio, tone, unicast

SETTING = {s.name: s for s in le_audio.BAP_LC3_SETTINGS}["48_5"]


def add_virtual_earbud(device, location, rates=(48000,),
                       durations=bap.SupportedFrameDuration.DURATION_7500_US_SUPPORTED,
                       octets=(75, 155), available=bap.ContextType.MEDIA | bap.ContextType.GAME):
    """A virtual earbud; by default it takes what the AZ100 takes at 48 kHz, 7.5 ms."""
    device.cis_enabled = True
    device.add_service(
        PublishedAudioCapabilitiesService(
            supported_source_context=bap.ContextType.PROHIBITED,
            supported_sink_context=bap.ContextType.MEDIA | bap.ContextType.GAME | bap.ContextType.UNSPECIFIED,
            available_source_context=bap.ContextType.PROHIBITED,
            available_sink_context=available,
            sink_pac=[
                PacRecord(
                    coding_format=hci.CodingFormat(hci.CodecID.LC3),
                    codec_specific_capabilities=bap.CodecSpecificCapabilities(
                        supported_sampling_frequencies=bap.SupportedSamplingFrequency.from_hz(
                            list(rates)
                        ),
                        supported_frame_durations=durations,
                        supported_audio_channel_count=[1],
                        min_octets_per_codec_frame=octets[0],
                        max_octets_per_codec_frame=octets[1],
                        supported_max_codec_frames_per_sdu=1,
                    ),
                )
            ],
            sink_audio_locations=location,
        )
    )
    device.add_service(AudioStreamControlService(device, sink_ase_id=[1, 2]))


async def test_session_on_virtual_earbuds():
    devices = Devices(3)
    devices[0].cis_enabled = True
    # Earbud 1 is the right one, earbud 2 the left one: the session must sort them.
    add_virtual_earbud(devices[1], bap.AudioLocation.FRONT_RIGHT)
    add_virtual_earbud(devices[2], bap.AudioLocation.FRONT_LEFT)
    await devices.setup_connection()
    devices[0].pairing_config_factory = earbuds_info.just_works_pairing
    connections = [c for c in devices[0].connections.values() if c.peer_address != devices[0].random_address]
    for connection in connections:
        await asyncio.wait_for(connection.pair(), 10)

    session = await asyncio.wait_for(
        unicast.open_session(
            devices[0], connections, SETTING, presentation_delay_us=20000,
            retransmission_number=5, max_transport_latency_ms=15,
        ),
        30,
    )
    assert [e.side for e in session.earbuds] == ["left", "right"]
    assert [e.cis_id for e in session.earbuds] == [1, 2]
    for earbud in session.earbuds:
        state = await earbud.ase.read_state(earbud.sink_ase_id)
        assert state["state"] == "STREAMING"
        assert earbud.cis_link is not None
        assert earbud.codec_configured["codec_configuration"]["octets_per_codec_frame"] == 117
    description = session.describe()
    assert description["presentation_delay_us"] == 20000
    assert len(description["earbuds"]) == 2

    # Send a few real LC3 frames through the pacer.
    pacers = [unicast.CisPacer(e.cis_link, depth=2, stall_timeout=0.05) for e in session.earbuds]
    results = await asyncio.wait_for(
        asyncio.gather(
            *[
                tone.stream_tone(e, p, SETTING, 440.0, 0.1, 20, 300.0, 1000.0)
                for e, p in zip(session.earbuds, pacers)
            ]
        ),
        30,
    )
    assert [r["frames"] for r in results] == [20, 20]
    assert results[0]["lc3_delay_us"] == 4000
    assert results[0]["write_intervals"]["count"] == 19

    problems = await asyncio.wait_for(unicast.close_session(session), 30)
    for earbud in session.earbuds:
        state = await earbud.ase.read_state(earbud.sink_ase_id)
        assert state["state"] in ("IDLE", "CODEC_CONFIGURED", "RELEASING"), state
    assert all("disable" not in p and "release" not in p for p in problems), problems


def test_tone_frame_is_beeping_sine():
    rate = 48000
    on = tone.tone_frame(0, 360, rate, 440.0, 0.5, 300.0, 1000.0)
    assert len(on) == 360 and max(abs(x) for x in on) <= 0.5
    # 500 ms is in the silent part of a 300 ms on / 1000 ms period beep.
    off = tone.tone_frame(rate // 2, 360, rate, 440.0, 0.5, 300.0, 1000.0)
    assert max(abs(x) for x in off) == 0.0
    steady = tone.tone_frame(rate // 2, 360, rate, 440.0, 0.5, None, 1000.0)
    assert max(abs(x) for x in steady) > 0.4


def test_lc3_round_trip_keeps_the_tone():
    encoder = lc3.Encoder(7500, 48000, 1)
    decoder = lc3.Decoder(7500, 48000, 1)
    samples = encoder.get_frame_samples()
    energy = 0.0
    for k in range(20):
        pcm = tone.tone_frame(k * samples, samples, 48000, 1000.0, 0.5, None, 1000.0)
        out = decoder.decode(encoder.encode(pcm, 117))
        if k >= 2:  # past the codec delay
            energy += sum(x * x for x in out) / samples
    rms = (energy / 18) ** 0.5
    assert 0.3 < rms < 0.4  # 0.5 / sqrt(2) = 0.354


def test_interval_stats():
    stats = unicast.interval_stats([0.0, 0.0075, 0.015, 0.0235])
    assert stats["count"] == 3
    assert stats["max_ms"] == 8.5 and stats["min_ms"] == 7.5


def test_parse_member():
    public = tone.parse_member("AA:AA:AA:AA:AA:02/P")
    assert public.address_type == hci.Address.PUBLIC_DEVICE_ADDRESS
    assert str(public) == "AA:AA:AA:AA:AA:02/P"


def test_interval_stats_counts_long_gaps():
    stats = unicast.interval_stats([0.0, 0.0075, 0.030, 0.0375], nominal_ms=7.5)
    assert stats["over_2x"] == 1 and stats["over_3x"] == 0


def _write_wav(path, rate, seconds, left_hz, right_hz):
    import math
    import struct
    import wave

    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        frames = bytearray()
        for n in range(int(rate * seconds)):
            l = int(16000 * math.sin(2 * math.pi * left_hz * n / rate))
            r = int(16000 * math.sin(2 * math.pi * right_hz * n / rate))
            frames += struct.pack("<hh", l, r)
        wav.writeframes(bytes(frames))


def _dominant_hz(samples, rate):
    # Count zero crossings: good enough for a pure tone.
    crossings = sum(1 for a, b in zip(samples, samples[1:]) if (a < 0) != (b < 0))
    return crossings * rate / (2 * len(samples))


def test_decode_audio_file_with_ffmpeg_resamples_and_keeps_channels(tmp_path):
    import shutil

    import pytest

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not on PATH")
    path = tmp_path / "stereo.wav"
    _write_wav(path, 44100, 0.5, 300.0, 900.0)
    left, right = tone.decode_audio_file(path, 48000, 10.0)
    assert abs(len(left) - 24000) < 200 and len(left) == len(right)
    assert abs(_dominant_hz(left[1000:20000], 48000) - 300) < 10
    assert abs(_dominant_hz(right[1000:20000], 48000) - 900) < 10


def test_decode_wav_without_ffmpeg(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(tone.shutil, "which", lambda name: None)
    path = tmp_path / "stereo.wav"
    _write_wav(path, 48000, 0.2, 300.0, 900.0)
    left, right = tone.decode_audio_file(path, 48000, 10.0)
    assert len(left) == 9600 and abs(max(left) - 16000 / 32768) < 0.01
    with pytest.raises(tone.SetupError):
        tone.decode_audio_file(path, 32000, 10.0)  # wrong rate and no ffmpeg


class SharedIsoQueue:
    """The parts of Bumble's (shared) ISO DataPacketQueue that the pacers read."""

    def __init__(self):
        import types

        self._connection_state = {}
        self._packets = []
        self.handlers = []
        self.types = types

    def on(self, _name, handler):
        self.handlers.append(handler)

    def complete(self, handle):
        self._connection_state[handle].in_flight -= 1
        for handler in self.handlers:
            handler()


class SharedLink:
    def __init__(self, queue, handle):
        self.handle = handle
        self.data_packet_queue = queue
        queue._connection_state[handle] = queue.types.SimpleNamespace(in_flight=0)

    def write(self, _sdu):
        self.data_packet_queue._connection_state[self.handle].in_flight += 1


async def test_cig_pacer_does_not_wait_for_one_late_completion():
    queue = SharedIsoQueue()
    left, right = SharedLink(queue, 0x60), SharedLink(queue, 0x61)
    pacers = [unicast.CisPacer(link, depth=1, stall_timeout=1.0) for link in (left, right)]
    group = unicast.CigPacer(pacers, stall_timeout=0.05, grace_s=0.002)
    await group.wait_room()
    for pacer in pacers:
        pacer.send(b"1")
    queue.complete(0x60)  # left on time, right's completion is late
    started = time.perf_counter()
    assert await group.wait_room() == []
    assert time.perf_counter() - started < 0.04  # the grace, not the stall timeout
    assert group.late_sends == [0, 1] and group.stalls == 0
    assert group.one_frame_late == 1
    for pacer in pacers:
        pacer.send(b"2")  # right now has two pending: one over its depth
    queue.complete(0x60)
    started = time.perf_counter()
    assert await group.wait_room() == []  # a second late one does not hold up the left
    assert time.perf_counter() - started < 0.04
    assert group.late_sends == [0, 2] and group.stalls == 0
    assert group.one_frame_late is None  # growing backlog, not a steady offset


async def test_a_loss_burst_on_one_earbud_does_not_hold_up_the_other():
    """2026-12-09: bursts of unacknowledged SDUs on the right earbud (its
    completions ~11 ms late) stalled both earbuds for the stall timeout once
    the right had two pending; now the left goes on at its own pace, and the
    right is skipped only when it is more than `lag_allowance` behind."""
    queue = SharedIsoQueue()
    left, right = SharedLink(queue, 0x60), SharedLink(queue, 0x61)
    pacers = [unicast.CisPacer(link, depth=1, stall_timeout=1.0) for link in (left, right)]
    group = unicast.CigPacer(pacers, stall_timeout=0.05, grace_s=0.002)
    assert await group.wait_room() == []
    for pacer in pacers:
        pacer.send(b"0")
    skips = []
    for _ in range(6):  # the right earbud's completions do not come for six events
        queue.complete(0x60)
        started = time.perf_counter()
        skip = await group.wait_room()
        assert time.perf_counter() - started < 0.04  # the grace, never the stall timeout
        skips.append(skip)
        for index, pacer in enumerate(pacers):
            if index not in skip:
                pacer.send(b"x")
    # Up to depth 1 + lag_allowance 2 pending the right gets its SDU late;
    # beyond that it is left out, so it never piles up.
    assert skips == [[], [], [], [1], [1], [1]]
    assert pacers[1].pending() == 4
    assert group.stalls == 0 and group.late_sends == [0, 3] and group.skipped == [0, 3]


async def test_a_lagging_earbud_does_not_take_the_other_ones_iso_buffer():
    """Bumble holds back SDUs beyond the card's ISO buffers, in order: a
    lagging CIS's SDU written first would delay the other CIS's."""
    queue = SharedIsoQueue()
    queue.max_in_flight, queue._in_flight = 3, 0
    left, right = SharedLink(queue, 0x60), SharedLink(queue, 0x61)
    pacers = [unicast.CisPacer(link, depth=1, stall_timeout=1.0) for link in (right, left)]  # right first
    group = unicast.CigPacer(pacers, stall_timeout=0.05, grace_s=0.002)
    queue._connection_state[0x61].in_flight = 2  # right: two late completions
    queue._in_flight = 2
    assert await group.wait_room() == [0]  # one buffer left: it goes to the left earbud
    assert group.skipped == [1, 0] and group.late_sends == [0, 0]
    queue.max_in_flight = 8
    assert await group.wait_room() == []  # room for both: the right gets its SDU late
    assert group.late_sends == [1, 0]


def test_sync_watch_counts_writes_the_pacer_left_out():
    import types

    from leaudio import play

    session = types.SimpleNamespace(earbuds=[types.SimpleNamespace(cis_handle=0x60),
                                             types.SimpleNamespace(cis_handle=0x61)], device=None)
    watch = play.SyncWatch(session, 7.5)
    watch.note_skip(1)  # the right earbud's SDU was left out once: one sequence number behind
    t = 2_000_000
    watch.check((200, t), (199, t))
    assert watch.offset_us == 0 and watch.pending_skips == [0, 0]


async def test_cig_pacer_without_grace_waits_for_both():
    queue = SharedIsoQueue()
    links = [SharedLink(queue, 0x60), SharedLink(queue, 0x61)]
    pacers = [unicast.CisPacer(link, depth=1, stall_timeout=1.0) for link in links]
    group = unicast.CigPacer(pacers, stall_timeout=0.03)
    for pacer in pacers:
        pacer.send(b"1")
    queue.complete(0x60)
    await group.wait_room()
    assert group.stalls == 1 and group.late_sends == [0, 0]


class FakeLink:
    """An ACL link with the parts of Bumble's Connection that close_session uses."""

    EVENT_DISCONNECTION = "disconnection"

    def __init__(self, handle):
        self.handle = handle
        self.listeners = []

    def on(self, event, handler):
        self.listeners.append(handler)

    def remove_listener(self, event, handler):
        self.listeners.remove(handler)

    def drop(self, device, reason=0x15):  # Bumble: the device's table first, then listeners
        device.connections.pop(self.handle, None)
        for handler in list(self.listeners):
            handler(reason)


def fake_session(disable, sides=("left",), release=None):
    class Ase:
        def __init__(self, side):
            self.side = side

        async def disable(self, _ase_id):
            await disable(self.side)

        async def release(self, _ase_id):
            if release is not None:
                await release(self.side)

    async def send_sync_command(_command):
        return None

    earbuds = []
    connections = {}
    for handle, side in enumerate(sides, 1):
        connections[handle] = FakeLink(handle)
        earbuds.append(types.SimpleNamespace(connection=connections[handle], ase=Ase(side), sink_ase_id=1,
                                             side=side, cis_link=None))
    device = types.SimpleNamespace(connections=connections, send_sync_command=send_sync_command,
                                   host=types.SimpleNamespace(connections=dict(connections)))
    return types.SimpleNamespace(earbuds=earbuds, device=device,
                                 parameters=types.SimpleNamespace(cig_id=1))


async def test_close_session_survives_an_earbud_leaving_mid_request():
    loop = asyncio.get_running_loop()

    async def disable(_side):  # Bumble cancels the pending GATT request when the link drops
        future = loop.create_future()
        loop.call_soon(future.cancel)
        await future

    problems = await unicast.close_session(fake_session(disable))
    assert any("earbud left" in p for p in problems), problems


async def test_close_session_still_stops_when_we_are_cancelled():
    async def disable(_side):
        await asyncio.sleep(10)

    task = asyncio.ensure_future(unicast.close_session(fake_session(disable)))
    await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("close_session swallowed our own cancellation")


async def test_earbuds_already_gone_are_not_asked_anything():
    called = []

    async def disable(_side):
        called.append("disable")

    session = fake_session(disable)
    session.device.connections.clear()  # the earbud went back into the case
    assert await unicast.close_session(session) == []
    assert called == []


def test_stream_offset_between_the_earbuds():
    t = 1_000_000
    assert unicast.stream_offset_us((100, t), (100, t), 7500) == 0
    assert unicast.stream_offset_us((101, t + 7500), (100, t), 7500) == 0  # read straddled an event
    assert unicast.stream_offset_us((99, t), (100, t), 7500) == 7500  # a plays a frame late
    assert unicast.stream_offset_us((100, t), (99, t), 7500) == -7500
    assert unicast.stream_offset_us((99, t), (100, t), 7500, a_skipped=1) == 0  # after skipping one
    assert unicast.stream_offset_us((0, 5000), (0xFFFF, 0xFFFFFFFF - 2499), 7500) == 0  # both counters wrap


def sync_watch():
    from leaudio import play

    session = types.SimpleNamespace(earbuds=[types.SimpleNamespace(cis_handle=0x60),
                                             types.SimpleNamespace(cis_handle=0x61)], device=None)
    return play.SyncWatch(session, 7.5)


def test_sync_watch_requires_fresh_consistent_offsets():
    watch = sync_watch()
    watch.check((99, 1000000), (100, 1000000))
    watch.check((200, 1750000), (199, 1750000))  # now the opposite ear
    watch.check((200, 1750000), (199, 1750000))  # duplicate
    watch.check((300, 2500000), (299, 2500000))
    watch.check(None, (399, 3250000))  # read failed
    watch.check((500, 4000000), (499, 4000000))
    watch.check((600, 4750000), (598, 4750000))  # different magnitude
    assert watch.realigns == 0
    watch.check((700, 5500000), (698, 5500000))
    assert watch.pending_skips == [0, 1]  # drain one, then remeasure


def test_sync_watch_rejects_counter_jumps_but_handles_rollover():
    watch = sync_watch()
    for i in range(3):
        watch.check((i, 7500 * i), (1000 + i, 7500 * i))
    assert watch.pending_skips == [0, 0]
    watch = sync_watch()
    watch.check((65534, 0xFFFFFFFF - 7499), (65535, 0xFFFFFFFF - 7499))
    watch.check((0, 7500), (1, 7500))
    assert watch.pending_skips == [1, 0]


@pytest.mark.parametrize("lagging,depth", [(0, 1), (1, 2)])
async def test_frozen_tx_sync_drains_a_persistent_extra_frame(monkeypatch, lagging, depth):
    queue = SharedIsoQueue()
    pacers = [unicast.CisPacer(SharedLink(queue, handle), depth, 1.0) for handle in (0x60, 0x61)]
    group = unicast.CigPacer(pacers, stall_timeout=0.1, grace_s=0.0)
    watch = sync_watch()
    for i, pacer in enumerate(pacers):
        for _ in range(depth + int(i == lagging)):
            pacer.send(b"queued")

    async def quality(device, handle):
        assert handle == pacers[lagging].link.handle
        return {"tx_unacked_packets": 20, "tx_flushed_packets": 3}

    monkeypatch.setattr(unicast, "read_link_quality", quality)
    for n in range(120):
        if n % 30 == 0:
            watch.check((0, 0), (0, 0))  # frozen, previously reported as perfect sync
            await watch.check_backlog()
        for pacer in pacers:
            queue.complete(pacer.link.handle)
        assert await group.wait_room() == []
        watch.observe_queue(group.one_frame_late)
        for i, pacer in enumerate(pacers):
            if not watch.take_skip(i):
                pacer.send(b"next")
    assert watch.realigns == 1 and watch.skipped[lagging] == 1
    assert [p.pending() for p in pacers] == [depth, depth]


async def test_queue_fallback_ignores_loss_bursts_and_rechecks_before_skipping(monkeypatch):
    watch = sync_watch()
    losses = 0

    async def quality(device, handle):
        return {"tx_unacked_packets": losses, "tx_flushed_packets": 0}

    monkeypatch.setattr(unicast, "read_link_quality", quality)
    for losses in range(5):
        for _ in range(30):
            watch.observe_queue(0)
        await watch.check_backlog()
        assert watch.realigns == 0
    for _ in range(30):
        watch.observe_queue(0)
    await watch.check_backlog()
    watch.observe_queue(None)  # recovered before the next write
    assert watch.realigns == 0 and not watch.take_skip(0)


def test_sync_watch_skips_on_the_lagging_earbud_after_two_readings():
    watch = sync_watch()
    t = 2_000_000
    watch.check((99, t), (100, t))  # left a frame late: once could be a fluke
    assert watch.pending_skips == [0, 0]
    watch.check((199, t + 750_000), (200, t + 750_000))
    assert watch.pending_skips == [1, 0] and watch.realigns == 1
    assert watch.take_skip(0) and not watch.take_skip(0) and not watch.take_skip(1)
    watch.check((299, t + 1_500_000), (300, t + 1_500_000))  # one write fewer on the left: in step
    assert watch.offset_us == 0 and watch.pending_skips == [0, 0]
    snap = watch.snapshot()
    assert snap["realigns"] == 1 and snap["worst_us"] == 7500


def test_plan_streams_for_each_kind_of_device():
    L, R = unicast.LEFT, unicast.RIGHT
    plan = unicast.StreamPlan
    assert unicast.plan_streams(L, [1], [1, 2]) == [plan(1, L, 1)]  # an AZ100 earbud
    assert unicast.plan_streams(R, [1], [3]) == [plan(3, R, 1)]
    assert unicast.plan_streams(L | R, [1, 2], [1]) == [plan(1, L | R, 2)]  # stereo in one SDU
    assert unicast.plan_streams(L | R, [1], [1, 2]) == [plan(1, L, 1), plan(2, R, 1)]  # two ASEs
    assert unicast.plan_streams(L | R, [1], [1]) == [plan(1, 0, 1)]  # one channel only: mono mix
    assert unicast.plan_streams(0x4, [1], [1]) == [plan(1, 0, 1)]  # front center: mono
    assert unicast.plan_streams(0, [1], [1]) == [plan(1, 0, 1)]


def add_virtual_headset(device, channel_counts, sink_ase_ids):
    device.cis_enabled = True
    device.add_service(
        PublishedAudioCapabilitiesService(
            supported_source_context=bap.ContextType.PROHIBITED,
            supported_sink_context=bap.ContextType.MEDIA,
            available_source_context=bap.ContextType.PROHIBITED,
            available_sink_context=bap.ContextType.MEDIA,
            sink_pac=[
                PacRecord(
                    coding_format=hci.CodingFormat(hci.CodecID.LC3),
                    codec_specific_capabilities=bap.CodecSpecificCapabilities(
                        supported_sampling_frequencies=bap.SupportedSamplingFrequency.from_hz([48000]),
                        supported_frame_durations=bap.SupportedFrameDuration.DURATION_7500_US_SUPPORTED,
                        supported_audio_channel_count=channel_counts,
                        min_octets_per_codec_frame=75,
                        max_octets_per_codec_frame=155,
                        supported_max_codec_frames_per_sdu=max(channel_counts),
                    ),
                )
            ],
            sink_audio_locations=bap.AudioLocation.FRONT_LEFT | bap.AudioLocation.FRONT_RIGHT,
        )
    )
    device.add_service(AudioStreamControlService(device, sink_ase_id=sink_ase_ids))


async def open_on_virtual_headset(channel_counts, sink_ase_ids):
    devices = TwoDevices()
    devices[0].cis_enabled = True
    add_virtual_headset(devices[1], channel_counts, sink_ase_ids)
    await devices.setup_connection()
    devices[0].pairing_config_factory = earbuds_info.just_works_pairing
    connection = devices.connections[0]
    await asyncio.wait_for(connection.pair(), 10)
    session = await asyncio.wait_for(
        unicast.open_session(devices[0], [connection], SETTING, presentation_delay_us=20000,
                             retransmission_number=2, max_transport_latency_ms=8),
        30,
    )
    return session


async def send_tone(session, frames=10):
    pacers = [unicast.CisPacer(e.cis_link, depth=2, stall_timeout=0.05) for e in session.earbuds]
    return await asyncio.wait_for(asyncio.gather(*[
        tone.stream_tone(e, p, SETTING, 440.0, 0.1, frames, 300.0, 1000.0)
        for e, p in zip(session.earbuds, pacers)]), 30)


async def test_stereo_headset_gets_both_channels_in_one_stream():
    session = await open_on_virtual_headset([1, 2], [1])
    [endpoint] = session.earbuds
    assert endpoint.sides == ["left", "right"] and endpoint.channels == 2
    config = endpoint.codec_configured["codec_configuration"]
    assert config["octets_per_codec_frame"] == 117  # per channel; the SDU carries two
    assert session.describe()["earbuds"][0]["channels"] == 2
    assert (await endpoint.ase.read_state(endpoint.sink_ase_id))["state"] == "STREAMING"
    sizes = []
    write = endpoint.cis_link.write
    endpoint.cis_link.write = lambda sdu: (sizes.append(len(sdu)), write(sdu))
    [result] = await send_tone(session)
    assert result["frames"] == 10 and set(sizes) == {2 * 117}  # a left and a right LC3 frame each
    await asyncio.wait_for(unicast.close_session(session), 30)


async def test_headset_with_two_endpoints_gets_one_stream_per_side():
    session = await open_on_virtual_headset([1], [1, 2])
    assert [e.side for e in session.earbuds] == ["left", "right"]
    assert session.earbuds[0].connection is session.earbuds[1].connection  # one device, two CIS
    assert [e.cis_id for e in session.earbuds] == [1, 2]
    results = await send_tone(session)
    assert [r["frames"] for r in results] == [10, 10]
    await asyncio.wait_for(unicast.close_session(session), 30)


def test_realtime_hints_are_undone_when_the_stream_ends():
    import gc
    import sys

    threshold = gc.get_threshold()
    kernel32 = unicast._kernel32() if sys.platform == "win32" else None
    priority = kernel32.GetPriorityClass(kernel32.GetCurrentProcess()) if kernel32 else None
    thread_priority = kernel32.GetThreadPriority(kernel32.GetCurrentThread()) if kernel32 else None
    done = unicast.realtime_hints()
    try:
        assert gc.get_freeze_count() > 0 and gc.get_threshold()[0] == 50_000
        assert unicast.realtime_hints() == {"gc": "already set"}  # a second call does not stack
        if kernel32:
            assert kernel32.GetPriorityClass(kernel32.GetCurrentProcess()) == 0x80  # HIGH
            if done["mmcss"]:  # MMCSS runs the thread above HIGHEST (2): 25 - 13 = 12 measured
                assert kernel32.GetThreadPriority(kernel32.GetCurrentThread()) > 2
    finally:
        unicast.end_realtime_hints()
    assert gc.get_freeze_count() == 0 and gc.get_threshold() == threshold
    if kernel32:
        assert kernel32.GetPriorityClass(kernel32.GetCurrentProcess()) == priority
        assert kernel32.GetThreadPriority(kernel32.GetCurrentThread()) == thread_priority
    unicast.end_realtime_hints()  # nothing to undo: no error


@pytest.mark.skipif(sys.platform != "win32", reason="MMCSS is Windows only")
def test_usb_event_thread_takes_mmcss_only_while_streaming(monkeypatch):
    """Registration works only from inside the thread: the wrapper around
    the libusb event call does it there, and one boost serves every stream
    of a card session (the wrapper stays on the context)."""
    import threading
    import types

    calls = []
    monkeypatch.setattr(unicast, "mmcss_begin", lambda: calls.append(("begin", threading.get_ident())) or 7)
    monkeypatch.setattr(unicast, "mmcss_end", lambda handle: calls.append(("end", threading.get_ident(), handle)))

    class Context:
        interrupted = 0

        def handleEvents(self):
            return "events"

        def interruptEventHandler(self):
            self.interrupted += 1

    context = Context()
    transport = types.SimpleNamespace(context=context)

    def event_thread_pass():
        thread = threading.Thread(target=lambda: results.append((context.handleEvents(), threading.get_ident())))
        thread.start()
        thread.join()

    results = []
    boost = unicast.UsbThreadBoost.of(transport)
    event_thread_pass()
    assert calls == [] and results[-1][0] == "events"  # not streaming: nothing
    boost.start()
    event_thread_pass()
    assert calls == [("begin", results[-1][1])]  # in the event thread, not ours
    event_thread_pass()
    assert len(calls) == 1  # once per stream
    boost.stop()
    assert context.interrupted == 1  # woken, so it reverts at once
    event_thread_pass()
    assert calls[-1] == ("end", results[-1][1], 7)
    assert unicast.UsbThreadBoost.of(transport) is boost  # the next stream's
    boost.start()
    event_thread_pass()
    assert calls[-1][0] == "begin" and boost.registered == 2
    assert unicast.UsbThreadBoost.of(types.SimpleNamespace()).context is None  # no libusb: no-op


async def test_a_stream_that_fails_to_start_undoes_the_realtime_hints():
    """The hints used to be set before stream_live's try: an error in the
    set-up after them left the process at HIGH priority with GC frozen."""
    import gc
    import types

    from leaudio import capture, play

    broken = types.SimpleNamespace(side="left", sides=["left"], cis_link=None, cis_handle=1)  # no CIS: CisPacer fails
    session = types.SimpleNamespace(parameters=types.SimpleNamespace(setting=SETTING), earbuds=[broken],
                                    transport=None)
    reader = capture.FrameReader(capture.StereoRing(48000), 360, target_samples=720, hysteresis_samples=72)
    args = types.SimpleNamespace(depth=1, gain_db=0.0, seconds=0, stats_every=30.0, cis_grace_ms=1.5)
    with pytest.raises(AttributeError):
        await play.stream_live(session, reader, args, {})
    assert unicast._before_hints is None and gc.get_freeze_count() == 0


def test_pacers_take_their_listeners_off_the_shared_queue():
    """Bumble's ISO queue lives as long as the card session; the tray streams
    many times on it (2026-12-06: 3 more listeners after every stream)."""
    from bumble.host import DataPacketQueue

    queue = DataPacketQueue(max_packet_size=251, max_in_flight=8, send=lambda packet: None)
    links = [SharedLinkOn(queue, 0x60), SharedLinkOn(queue, 0x61)]
    for _ in range(3):
        pacers = [unicast.CisPacer(link, depth=1, stall_timeout=0.03) for link in links]
        group = unicast.CigPacer(pacers, stall_timeout=0.03, grace_s=0.0015)
        assert len(queue.listeners("flow")) == 3
        group.close()
        for pacer in pacers:
            pacer.close()
            pacer.close()  # twice is fine
        assert queue.listeners("flow") == []


class SharedLinkOn:
    def __init__(self, queue, handle):
        self.handle = handle
        self.data_packet_queue = queue


async def test_a_half_built_stream_is_cleaned_up(monkeypatch):
    from leaudio import ascs_client

    devices = Devices(3)
    devices[0].cis_enabled = True
    add_virtual_earbud(devices[1], bap.AudioLocation.FRONT_RIGHT)
    add_virtual_earbud(devices[2], bap.AudioLocation.FRONT_LEFT)
    await devices.setup_connection()
    devices[0].pairing_config_factory = earbuds_info.just_works_pairing
    connections = [c for c in devices[0].connections.values() if c.peer_address != devices[0].random_address]
    for connection in connections:
        await asyncio.wait_for(connection.pair(), 10)
    enable = ascs_client.AseClient.enable
    enabled = []

    async def enable_once(self, ase_id, metadata):
        if enabled:  # the second earbud refuses
            return {"response": "insufficient_resources"}
        enabled.append(ase_id)
        return await enable(self, ase_id, metadata)

    monkeypatch.setattr(ascs_client.AseClient, "enable", enable_once)
    sent = []
    send = devices[0].send_sync_command

    async def record(command, *args, **kwargs):
        sent.append(type(command).__name__)
        return await send(command, *args, **kwargs)

    monkeypatch.setattr(devices[0], "send_sync_command", record)
    with pytest.raises(RuntimeError, match="Enable"):
        await asyncio.wait_for(unicast.open_session(devices[0], connections, SETTING, presentation_delay_us=20000,
                                                    retransmission_number=2, max_transport_latency_ms=8), 30)
    assert "HCI_LE_Remove_CIG_Command" in sent
    client = ascs_client.AseClient(Peer(connections[0]))
    await client.start()
    for ase_id in client.sink_ase_ids:
        state = await client.read_state(ase_id)
        assert state["state"] in ("IDLE", "CODEC_CONFIGURED", "RELEASING"), state


async def test_discovery_cancels_the_other_earbud_on_failure(monkeypatch):
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def prepare(member):
        if member == "left":
            await started.wait()
            raise unicast.NoAnswer("left")
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(unicast, "prepare_earbud", prepare)
    with pytest.raises(unicast.NoAnswer, match="left"):
        await asyncio.wait_for(unicast.open_session(None, ["left", "right"], SETTING), 2)
    assert cleaned.is_set()


async def test_an_earbud_back_in_its_case_ends_the_stream_normally(caplog):
    """The CIS drops first (about a second before the ACL link, 2026-12-01):
    the stream ends at once and without an exception, and closing the session
    does not wait for a CIS that is gone."""
    import types

    from leaudio import capture, play

    devices = Devices(3)
    devices[0].cis_enabled = True
    add_virtual_earbud(devices[1], bap.AudioLocation.FRONT_RIGHT)
    add_virtual_earbud(devices[2], bap.AudioLocation.FRONT_LEFT)
    await devices.setup_connection()
    devices[0].pairing_config_factory = earbuds_info.just_works_pairing
    connections = [c for c in devices[0].connections.values() if c.peer_address != devices[0].random_address]
    for connection in connections:
        await asyncio.wait_for(connection.pair(), 10)
    session = await asyncio.wait_for(unicast.open_session(
        devices[0], connections, SETTING, presentation_delay_us=20000,
        retransmission_number=2, max_transport_latency_ms=8), 30)
    rate = SETTING.sampling_frequency_hz
    ring = capture.StereoRing(capacity_frames=rate)
    reader = capture.FrameReader(ring, rate * SETTING.frame_duration_us // 1_000_000,
                                 target_samples=rate // 100, hysteresis_samples=rate // 1000)
    args = types.SimpleNamespace(depth=1, gain_db=0.0, seconds=0, stats_every=30.0, cis_grace_ms=1.5,
                                 trace=False, keep_periods=20)
    report = {}
    right = session.earbuds[1]
    iso_queue = devices[0].host.iso_packet_queue  # one per card session: outlives the stream
    listeners_before = len(iso_queue.listeners("flow"))
    asyncio.get_running_loop().call_later(0.3, lambda: asyncio.ensure_future(right.cis_link.disconnect()))
    await asyncio.wait_for(play.stream_live(session, reader, args, report, stop=asyncio.Event()), 10)
    assert report["cis_lost"] == ["right"]
    assert len(report["cis_reasons"]) == 1
    assert "no ISO link for connection handle" not in caplog.text
    assert len(iso_queue.listeners("flow")) == listeners_before  # the pacers took theirs off again
    assert right.cis_link.handle not in devices[0].cis_links
    started = time.monotonic()
    problems = await asyncio.wait_for(unicast.close_session(session), 10)
    assert time.monotonic() - started < 3, problems  # no 5 s wait for the gone CIS
    assert not any("right CIS disconnect" in p for p in problems), problems


def lc3_record(rates, durations, low, high):
    return {"codec": "LC3", "capabilities": {"sampling_frequencies_hz": rates, "frame_durations_us": durations,
                                             "octets_per_frame": {"min": low, "max": high}}}


def test_choose_setting_follows_the_headphones():
    names = {s.name: s for s in le_audio.BAP_LC3_SETTINGS}
    az100 = [lc3_record([16000, 24000, 32000, 48000], [7500, 10000], 30, 155)]
    assert le_audio.choose_setting(names["48_5"], [az100, az100]) is names["48_5"]  # unchanged
    assert le_audio.choose_setting(names["48_6"], [az100]) is names["48_6"]
    # 10 ms frames only (7.5 ms is optional in BAP): 48 kHz kept, most octets that fit.
    ten_ms = [lc3_record([48000], [10000], 40, 120)]
    assert le_audio.choose_setting(names["48_5"], [ten_ms]).name == "48_4"
    # 48 kHz 7.5 ms but at most 100 octets: same frame duration first.
    small = [lc3_record([48000], [7500, 10000], 40, 100)]
    assert le_audio.choose_setting(names["48_5"], [small]).name == "48_3"
    assert le_audio.choose_setting(names["48_6"], [small]).name == "48_2"
    # Only what BAP requires of every sink (16_2, 24_2): the higher rate.
    mandatory = [lc3_record([16000, 24000], [10000], 40, 60)]
    assert le_audio.choose_setting(names["48_5"], [mandatory]).name == "24_2"
    # Both earbuds must take it: the setting they share.
    assert le_audio.choose_setting(names["48_5"], [ten_ms, small]).name == "48_2"
    assert le_audio.choose_setting(names["48_5"], [[lc3_record([48000], [10000], 20, 30)]]) is None
    assert le_audio.describe_lc3(mandatory) == "LC3 16/24 kHz, 10 ms, 40-60 B, 1 ch"


def test_choose_contexts_falls_back_to_unspecified():
    media, unspecified = unicast.CONTEXTS["media"], unicast.CONTEXTS["unspecified"]
    info = unicast.SinkInfo
    assert unicast.choose_contexts(media, [info(available_contexts=0x0FFF)] * 2) == media  # the AZ100
    assert unicast.choose_contexts(media, [info(available_contexts=unspecified)]) == unspecified
    assert unicast.choose_contexts(media, [info(available_contexts=0x0FFF), info(available_contexts=0x0003)]) \
        == unspecified
    assert unicast.choose_contexts(media, [info(available_contexts=0x0002)]) == media  # no way round it
    assert unicast.choose_contexts(media, [info(available_contexts=0), info()]) == media  # busy or unknown


async def test_adapted_session_streams_what_the_headphones_take():
    """Issue 3 (Vivo TWS 5 Pro: paired, no sound): headphones that do not
    take 48_5 get the best setting they do take, and 48 kHz audio from
    Windows is encoded to it (liblc3 downsamples)."""
    import types

    from leaudio import capture, play

    devices = Devices(3)
    devices[0].cis_enabled = True
    for device, location in ((devices[1], bap.AudioLocation.FRONT_RIGHT), (devices[2], bap.AudioLocation.FRONT_LEFT)):
        add_virtual_earbud(device, location, rates=(16000, 24000),
                           durations=bap.SupportedFrameDuration.DURATION_10000_US_SUPPORTED, octets=(40, 60),
                           available=bap.ContextType.UNSPECIFIED | bap.ContextType.GAME)
    await devices.setup_connection()
    devices[0].pairing_config_factory = earbuds_info.just_works_pairing
    connections = [c for c in devices[0].connections.values() if c.peer_address != devices[0].random_address]
    for connection in connections:
        await asyncio.wait_for(connection.pair(), 10)
    session = await asyncio.wait_for(unicast.open_session(
        devices[0], connections, SETTING, presentation_delay_us=20000,
        retransmission_number=2, max_transport_latency_ms=8, adapt=True), 30)
    setting = session.parameters.setting
    assert setting.name == "24_2" and session.parameters.contexts == unicast.CONTEXTS["unspecified"]
    for earbud in session.earbuds:
        configured = earbud.codec_configured["codec_configuration"]
        assert configured["sampling_frequency_hz"] == 24000 and configured["frame_duration_us"] == 10000
    pcm_rate = 48000  # what the tray captures from Windows
    frame = pcm_rate * setting.frame_duration_us // 1_000_000
    ring = capture.StereoRing(capacity_frames=pcm_rate)
    reader = capture.FrameReader(ring, frame, target_samples=pcm_rate // 100, hysteresis_samples=pcm_rate // 1000)
    written = [0]

    async def feed(_now, _reader, _pacers):  # a 1 kHz tone, one frame of it per SDU interval
        ring.write_interleaved(tone_frames(pcm_rate, written[0], frame), 2)
        written[0] += frame

    sent = {e.side: [] for e in session.earbuds}
    for earbud in session.earbuds:
        original = earbud.cis_link.write
        earbud.cis_link.write = lambda sdu, out=sent[earbud.side], original=original: (
            out.append(bytes(sdu)), original(sdu))[1]
    # The virtual controller reports no ISO completions: one SDU per 40 ms stall timeout.
    args = types.SimpleNamespace(depth=1, gain_db=0.0, seconds=0.5, stats_every=30.0, cis_grace_ms=1.5,
                                 trace=False, keep_periods=20)
    report = {}
    await asyncio.wait_for(play.stream_live(session, reader, args, report, on_tick=feed, stop=asyncio.Event()), 10)
    await asyncio.wait_for(unicast.close_session(session), 10)
    assert all(len(sdus) >= 8 for sdus in sent.values()), {k: len(v) for k, v in sent.items()}
    assert sent["left"] == sent["right"]  # identical PCM must stay paired through encoding and stalls
    assert {len(sdu) for sdus in sent.values() for sdu in sdus} == {60}
    # The SDUs are 24 kHz LC3 (240 samples each) and carry the tone.
    decoder = lc3.Decoder(10000, 24000, 1)
    decoded = [decoder.decode(sdu) for sdu in sent["left"]]
    assert {len(d) for d in decoded} == {240}
    assert max(abs(x) for d in decoded[-5:] for x in d) > 0.2


def tone_frames(rate, start, count):
    import math
    from array import array

    samples = array("f")
    for n in range(start, start + count):
        value = 0.3 * math.sin(2 * math.pi * 1000 * n / rate)
        samples.extend((value, value))
    return samples


async def test_an_earbud_that_does_not_answer_ends_the_setup_soon(monkeypatch):
    """2026-12-10: after a failed connection the earbuds' GATT answers went
    astray ("unexpected response, there is no pending request") and the setup
    waited 30 s for timeouts. Silence now ends it after MTU_TIMEOUT_S."""
    from bumble import att
    from bumble.device import Peer

    monkeypatch.setattr(unicast, "MTU_TIMEOUT_S", 0.05)
    connection = types.SimpleNamespace(gatt_client=None, peer_address="AA:AA:AA:AA:AA:01/P")

    async def silent(self, mtu):
        await asyncio.Event().wait()

    monkeypatch.setattr(Peer, "request_mtu", silent)
    with pytest.raises(unicast.NoAnswer, match="did not answer the MTU request"):
        await asyncio.wait_for(unicast.prepare_earbud(connection), 2)

    # An earbud that answers with an error goes on to discovery, as before.
    async def refuses(self, mtu):
        raise att.ATT_Error(att.ErrorCode.REQUEST_NOT_SUPPORTED)

    class Discovered(Exception):
        pass

    async def discover(self, uuids=()):
        raise Discovered()

    monkeypatch.setattr(Peer, "request_mtu", refuses)
    monkeypatch.setattr(Peer, "discover_services", discover)
    with pytest.raises(Discovered):
        await unicast.prepare_earbud(connection)


async def test_earbuds_that_leave_while_the_stream_closes_cost_no_timeouts():
    """2026-12-11 14:16:51: both earbuds went into the case as the stream
    ended; three requests to links that had just gone ("connection 0x0801
    not found") waited 5 s each before the tray went back to waiting."""
    asked = []

    async def disable(side):
        asked.append(f"{side} disable")
        if side == "left":  # its link ends while we wait; the answer never comes
            asyncio.get_running_loop().call_later(0.02, session.earbuds[0].connection.drop, session.device)
            # The right one's link is gone in Bumble's host already (it only
            # warns "not found" for what is sent there), not yet in the device.
            session.device.host.connections.pop(2)
        await asyncio.Event().wait()

    async def release(side):
        asked.append(f"{side} release")

    session = fake_session(disable, sides=("left", "right"), release=release)
    problems = await asyncio.wait_for(unicast.close_session(session), 1)
    assert asked == ["left disable"]
    assert problems == ["left disable: the link ended (earbud left)"]
    assert all(not e.connection.listeners for e in session.earbuds)
