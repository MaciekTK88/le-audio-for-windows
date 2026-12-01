import struct

from bumble import hci
from bumble.profiles import bap, csip
from bumble.profiles.pacs import PacRecord

from leaudio import le_audio


def lc3_pac(rates, durations, octets=(26, 155), extra_meta=b"") -> bytes:
    record = PacRecord(
        coding_format=hci.CodingFormat(hci.CodecID.LC3),
        codec_specific_capabilities=bap.CodecSpecificCapabilities(
            supported_sampling_frequencies=bap.SupportedSamplingFrequency.from_hz(rates),
            supported_frame_durations=durations,
            supported_audio_channel_count=[1],
            min_octets_per_codec_frame=octets[0],
            max_octets_per_codec_frame=octets[1],
            supported_max_codec_frames_per_sdu=1,
        ),
    )
    return bytes([1]) + bytes(record)


def test_pac_records_from_bumble_encoding():
    data = lc3_pac(
        [16000, 24000, 48000],
        bap.SupportedFrameDuration.DURATION_7500_US_SUPPORTED
        | bap.SupportedFrameDuration.DURATION_10000_US_SUPPORTED,
    )
    (record,) = le_audio.pac_records(data)
    assert record["codec"] == "LC3"
    caps = record["capabilities"]
    assert caps["sampling_frequencies_hz"] == [16000, 24000, 48000]
    assert caps["frame_durations_us"] == [7500, 10000]
    assert caps["octets_per_frame"] == {"min": 26, "max": 155}
    assert caps["channel_counts"] == [1]


def test_pac_record_with_missing_optional_fields():
    # Only sampling frequency + frame duration + octets: Bumble's parser would
    # still work here, but a record without octets would make it raise.
    caps = bytes([3, 0x01]) + struct.pack("<H", 0x0080) + bytes([2, 0x02, 0x02])
    data = bytes([1]) + bytes([0x06, 0, 0, 0, 0]) + bytes([len(caps)]) + caps + bytes([0])
    (record,) = le_audio.pac_records(data)
    assert record["capabilities"]["sampling_frequencies_hz"] == [48000]
    assert record["capabilities"]["frame_durations_us"] == [10000]
    assert "octets_per_frame" not in record["capabilities"]


def test_probe_settings_pick_largest_fitting_octets():
    records = le_audio.pac_records(
        lc3_pac(
            [16000, 48000],
            bap.SupportedFrameDuration.DURATION_7500_US_SUPPORTED
            | bap.SupportedFrameDuration.DURATION_10000_US_SUPPORTED,
            octets=(30, 120),
        )
    )
    names = [s.name for s in le_audio.probe_settings(records)]
    # 48_5 (117) fits 7.5 ms, 48_4 (120) fits 10 ms; 48_6 (155) does not.
    assert names == ["16_1", "16_2", "48_5", "48_4"]


def test_ase_state_codec_configured():
    config = le_audio.codec_config_for(le_audio.BAP_LC3_SETTINGS[7], 0x1)  # 48_2
    config_bytes = bytes(config)
    value = (
        bytes([3, 1])
        + struct.pack("<BBBH", 0, 0x02, 2, 20)
        + (10000).to_bytes(3, "little")
        + (40000).to_bytes(3, "little")
        + (15000).to_bytes(3, "little")
        + (40000).to_bytes(3, "little")
        + bytes(hci.CodingFormat(hci.CodecID.LC3))
        + bytes([len(config_bytes)])
        + config_bytes
    )
    state = le_audio.ase_state(value)
    assert state["ase_id"] == 3 and state["state"] == "CODEC_CONFIGURED"
    assert state["preferred_phy"] == ["2M"]
    assert state["max_transport_latency_ms"] == 20
    assert state["presentation_delay_min_us"] == 10000
    assert state["preferred_presentation_delay_min_us"] == 15000
    assert state["codec"]["codec"] == "LC3"
    assert state["codec_configuration"] == {
        "sampling_frequency_hz": 48000,
        "frame_duration_us": 10000,
        "audio_channel_allocation": ["FRONT_LEFT"],
        "octets_per_codec_frame": 100,
        "codec_frames_per_sdu": 1,
    }


def test_ase_state_short_values():
    assert le_audio.ase_state(bytes([1, 0])) == {"ase_id": 1, "state": "IDLE"}
    assert le_audio.ase_state(b"\x01") == {"raw": "01"}


def test_control_point_response():
    response = le_audio.ase_control_point_response(bytes([1, 2, 1, 0, 0, 2, 7, 3]))
    assert response["responses"] == [
        {"ase_id": 1, "code": "success", "reason": 0},
        {"ase_id": 2, "code": "unsupported_configuration_parameter_value", "reason": 3},
    ]


def test_rsi_matches_only_own_set():
    sirk = bytes(range(16))
    rsi = csip.generate_rsi(sirk)
    assert le_audio.rsi_matches(sirk, rsi)
    assert not le_audio.rsi_matches(bytes(16), rsi)
    assert not le_audio.rsi_matches(sirk, rsi[:5])


def test_contexts_and_locations():
    contexts = le_audio.audio_contexts(struct.pack("<HH", 0x000C, 0x0002))
    assert contexts == {"sink": ["MEDIA", "GAME"], "source": ["CONVERSATIONAL"]}
    assert le_audio.audio_locations(0x3) == ["FRONT_LEFT", "FRONT_RIGHT"]
    assert le_audio.audio_locations(0) == ["MONO_AUDIO"]
