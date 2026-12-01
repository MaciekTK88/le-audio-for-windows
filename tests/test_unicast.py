import asyncio
import time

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


def add_virtual_earbud(device, location):
    device.cis_enabled = True
    device.add_service(
        PublishedAudioCapabilitiesService(
            supported_source_context=bap.ContextType.PROHIBITED,
            supported_sink_context=bap.ContextType.MEDIA | bap.ContextType.GAME,
            available_source_context=bap.ContextType.PROHIBITED,
            available_sink_context=bap.ContextType.MEDIA | bap.ContextType.GAME,
            sink_pac=[
                PacRecord(
                    coding_format=hci.CodingFormat(hci.CodecID.LC3),
                    codec_specific_capabilities=bap.CodecSpecificCapabilities(
                        supported_sampling_frequencies=bap.SupportedSamplingFrequency.from_hz(
                            [48000]
                        ),
                        supported_frame_durations=(
                            bap.SupportedFrameDuration.DURATION_7500_US_SUPPORTED
                        ),
                        supported_audio_channel_count=[1],
                        min_octets_per_codec_frame=75,
                        max_octets_per_codec_frame=155,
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
    await group.wait_room()
    assert time.perf_counter() - started < 0.04  # the grace, not the stall timeout
    assert group.late_sends == [0, 1] and group.stalls == 0
    for pacer in pacers:
        pacer.send(b"2")  # right now has two pending: one over its depth
    queue.complete(0x60)
    await group.wait_room()  # no second extra SDU: waits for the stall timeout
    assert group.late_sends == [0, 1] and group.stalls == 1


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


def fake_session(disable):
    import types

    class Ase:
        async def disable(self, _ase_id):
            await disable()

        async def release(self, _ase_id):
            pass

    async def send_sync_command(_command):
        return None

    connection = types.SimpleNamespace(handle=1)
    earbud = types.SimpleNamespace(connection=connection, ase=Ase(), sink_ase_id=1, side="left",
                                   cis_link=None)
    device = types.SimpleNamespace(connections={1: connection}, send_sync_command=send_sync_command)
    return types.SimpleNamespace(earbuds=[earbud], device=device,
                                 parameters=types.SimpleNamespace(cig_id=1))


async def test_close_session_survives_an_earbud_leaving_mid_request():
    loop = asyncio.get_running_loop()

    async def disable():  # Bumble cancels the pending GATT request when the link drops
        future = loop.create_future()
        loop.call_soon(future.cancel)
        await future

    problems = await unicast.close_session(fake_session(disable))
    assert any("earbud left" in p for p in problems), problems


async def test_close_session_still_stops_when_we_are_cancelled():
    async def disable():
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

    async def disable():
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


def test_sync_watch_skips_on_the_lagging_earbud_after_two_readings():
    import types

    from leaudio import play

    session = types.SimpleNamespace(earbuds=[types.SimpleNamespace(cis_handle=0x60),
                                             types.SimpleNamespace(cis_handle=0x61)], device=None)
    watch = play.SyncWatch(session, 7.5)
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
    unicast.realtime_hints()
    try:
        assert gc.get_freeze_count() > 0 and gc.get_threshold()[0] == 50_000
        assert unicast.realtime_hints() == {"gc": "already set"}  # a second call does not stack
        if kernel32:
            assert kernel32.GetPriorityClass(kernel32.GetCurrentProcess()) == 0x80  # HIGH
    finally:
        unicast.end_realtime_hints()
    assert gc.get_freeze_count() == 0 and gc.get_threshold() == threshold
    if kernel32:
        assert kernel32.GetPriorityClass(kernel32.GetCurrentProcess()) == priority
    unicast.end_realtime_hints()  # nothing to undo: no error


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


async def test_an_earbud_back_in_its_case_ends_the_stream_normally():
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
    asyncio.get_running_loop().call_later(0.3, lambda: asyncio.ensure_future(right.cis_link.disconnect()))
    await asyncio.wait_for(play.stream_live(session, reader, args, report, stop=asyncio.Event()), 10)
    assert report["cis_lost"] == ["right"]
    assert right.cis_link.handle not in devices[0].cis_links
    started = time.monotonic()
    problems = await asyncio.wait_for(unicast.close_session(session), 10)
    assert time.monotonic() - started < 3, problems  # no 5 s wait for the gone CIS
    assert not any("right CIS disconnect" in p for p in problems), problems
