import asyncio

from bumble import hci
from bumble.profiles import bap, csip
from bumble.profiles.ascs import AudioStreamControlService
from bumble.profiles.pacs import PacRecord, PublishedAudioCapabilitiesService
from bumble.testing.test_utils import TwoDevices

from leaudio import earbuds_info

SIRK = bytes.fromhex("000102030405060708090a0b0c0d0e0f")


def fake_earbud_services(device):
    """A virtual earbud built from Bumble's own LE Audio servers."""
    device.add_service(
        PublishedAudioCapabilitiesService(
            supported_source_context=bap.ContextType.CONVERSATIONAL,
            supported_sink_context=bap.ContextType.MEDIA | bap.ContextType.GAME,
            available_source_context=bap.ContextType.CONVERSATIONAL,
            available_sink_context=bap.ContextType.MEDIA | bap.ContextType.GAME,
            sink_pac=[
                PacRecord(
                    coding_format=hci.CodingFormat(hci.CodecID.LC3),
                    codec_specific_capabilities=bap.CodecSpecificCapabilities(
                        supported_sampling_frequencies=bap.SupportedSamplingFrequency.from_hz(
                            [16000, 48000]
                        ),
                        supported_frame_durations=(
                            bap.SupportedFrameDuration.DURATION_7500_US_SUPPORTED
                            | bap.SupportedFrameDuration.DURATION_10000_US_SUPPORTED
                        ),
                        supported_audio_channel_count=[1],
                        min_octets_per_codec_frame=26,
                        max_octets_per_codec_frame=155,
                        supported_max_codec_frames_per_sdu=1,
                    ),
                )
            ],
            sink_audio_locations=bap.AudioLocation.FRONT_RIGHT,
        )
    )
    device.add_service(AudioStreamControlService(device, sink_ase_id=[1], source_ase_id=[2]))
    device.add_service(
        csip.CoordinatedSetIdentificationService(
            set_identity_resolving_key=SIRK,
            set_identity_resolving_key_type=csip.SirkType.ENCRYPTED,
            coordinated_set_size=2,
            set_member_rank=2,
        )
    )


async def test_read_earbud_against_virtual_earbud():
    devices = TwoDevices()
    fake_earbud_services(devices[1])
    await devices.setup_connection()
    # Same pairing settings as the real run. CSIS characteristics need encryption,
    # and the encrypted SIRK is decrypted with the LTK from this pairing.
    devices[0].pairing_config_factory = earbuds_info.just_works_pairing
    await asyncio.wait_for(devices.connections[0].pair(), 10)

    report, sirk = await asyncio.wait_for(
        earbuds_info.read_earbud(devices.connections[0], probe=True, target_latencies=[1, 3]),
        30,
    )

    assert sirk == SIRK
    assert report["csis"]["coordinated_set_size"] == 2
    assert report["csis"]["set_member_rank"] == 2
    pacs = report["pacs"]
    assert pacs["sink_audio_locations"]["names"] == ["FRONT_RIGHT"]
    assert pacs["available_audio_contexts"]["sink"] == ["MEDIA", "GAME"]
    assert pacs["sink_pac"][0]["capabilities"]["sampling_frequencies_hz"] == [16000, 48000]
    assert len(report["ascs"]["sink"]) == 1 and len(report["ascs"]["source"]) == 1

    probes = report["latency_probes"]
    # 4 settings (16_1, 16_2, 48_5, 48_6) x 2 target latencies
    assert [p["setting"] for p in probes][::2] == ["16_1", "16_2", "48_5", "48_6"]
    assert len(probes) == 8
    for probe in probes:
        assert probe["response"] == "success", probe
        state = probe["state"]
        assert state["state"] == "CODEC_CONFIGURED"
        assert state["codec_configuration"]["audio_channel_allocation"] == ["FRONT_RIGHT"]
        assert "presentation_delay_min_us" in state

    summary = earbuds_info.summarize_latency(probes)
    assert summary is not None and summary["rough_end_to_end_ms"] > 0


def test_describe_ad_and_candidate():
    ad = [
        (0x09, b"Technics EAH-AZ100"),
        (0x03, bytes.fromhex("4e185318")),
        (0x16, bytes.fromhex("4e18") + bytes.fromhex("000c000000")),
        (0x2E, bytes.fromhex("aabbccddeeff")),
    ]
    info = earbuds_info.describe_ad(ad)
    assert info["name"] == "Technics EAH-AZ100"
    assert info["service_uuids"] == [0x184E, 0x1853]
    assert info["service_data"] == {"0x184E": "000c000000"}
    assert info["rsi"] == "aabbccddeeff"
    assert earbuds_info.is_candidate(info)
    assert not earbuds_info.is_candidate(earbuds_info.describe_ad([(0x09, b"Mouse")]))
    assert earbuds_info.is_candidate(
        earbuds_info.describe_ad([(0x16, bytes.fromhex("5318") + b"\x00")])
    )


def test_identity_is_random_static_and_stable(tmp_path):
    first = earbuds_info.load_identity(tmp_path)
    assert int(first["address"][:2], 16) & 0xC0 == 0xC0
    assert len(bytes.fromhex(first["irk"])) == 16
    assert earbuds_info.load_identity(tmp_path) == first


async def test_pairing_distributes_our_static_identity():
    """The earbud must learn the static address we connect from, not the public one."""
    devices = TwoDevices()
    await devices.setup_connection()
    devices[0].pairing_config_factory = earbuds_info.just_works_pairing
    identities = []
    devices[1].on("pairing", lambda keys: identities.append(keys))
    await asyncio.wait_for(devices.connections[0].pair(), 10)
    stored = await devices[1].keystore.get_all() if devices[1].keystore else []
    names = [name for name, _ in stored]
    assert str(devices[0].static_address) in names, names
    assert str(devices[0].public_address) not in names
