"""Parsing helpers for LE Audio GATT data (PACS, ASCS, CSIS), no I/O.

Written against the specs (PACS 1.0, ASCS 1.0, BAP 1.0.1, CSIS 1.0.1 and
Assigned Numbers 6.12) rather than Bumble's parsers, because Bumble's
CodecSpecificCapabilities.from_bytes raises when an optional field is missing.
Everything here is tolerant: unknown or short data is kept as hex.
"""

from __future__ import annotations

import dataclasses
import struct
from typing import Any

from bumble import hci
from bumble.profiles import bap, csip

# 16-bit service UUIDs.
UUID_PACS = 0x1850
UUID_ASCS = 0x184E
UUID_BASS = 0x184F
UUID_CAS = 0x1853
UUID_CSIS = 0x1846
UUID_TMAS = 0x1855
UUID_VCS = 0x1844
UUID_MICS = 0x184D
LE_AUDIO_SERVICE_UUIDS = {
    UUID_PACS: "PACS",
    UUID_ASCS: "ASCS",
    UUID_BASS: "BASS",
    UUID_CAS: "CAS",
    UUID_CSIS: "CSIS",
    UUID_TMAS: "TMAS",
    UUID_VCS: "VCS",
    UUID_MICS: "MICS",
}

SAMPLING_FREQUENCY_BITS = [
    8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000,
    88200, 96000, 176400, 192000, 384000,
]  # fmt: skip
# Codec_Specific_Configuration sampling frequency values (1-based index).
SAMPLING_FREQUENCY_VALUES = {i + 1: hz for i, hz in enumerate(SAMPLING_FREQUENCY_BITS)}

TARGET_LATENCY = {1: "low_latency", 2: "balanced", 3: "high_reliability"}
PHY_BITS = {1: "1M", 2: "2M", 4: "Coded"}


def ltv_items(data: bytes) -> list[tuple[int, bytes]]:
    """Split Length-Type-Value structures. A truncated tail is ignored."""
    items: list[tuple[int, bytes]] = []
    offset = 0
    while offset < len(data):
        length = data[offset]
        if length == 0:
            offset += 1
            continue
        if offset + 1 + length > len(data):
            break
        items.append((data[offset + 1], bytes(data[offset + 2 : offset + 1 + length])))
        offset += 1 + length
    return items


def _uint(value: bytes) -> int:
    return int.from_bytes(value, "little")


def coding_format(data: bytes) -> dict[str, Any]:
    codec_id, company_id, vendor_codec_id = struct.unpack_from("<BHH", data)
    try:
        name = hci.CodecID(codec_id).name
    except ValueError:
        name = f"0x{codec_id:02x}"
    result: dict[str, Any] = {"codec": name, "codec_id": codec_id}
    if codec_id == hci.CodecID.VENDOR_SPECIFIC:
        result["company_id"] = f"0x{company_id:04x}"
        result["vendor_codec_id"] = f"0x{vendor_codec_id:04x}"
    return result


def codec_capabilities(data: bytes) -> dict[str, Any]:
    """Codec_Specific_Capabilities LTVs (Assigned Numbers 6.12.4)."""
    caps: dict[str, Any] = {}
    for kind, value in ltv_items(data):
        if kind == 0x01 and len(value) >= 2:
            bits = _uint(value[:2])
            caps["sampling_frequencies_hz"] = [
                hz for i, hz in enumerate(SAMPLING_FREQUENCY_BITS) if bits & (1 << i)
            ]
        elif kind == 0x02 and value:
            bits = value[0]
            durations = []
            if bits & 0x01:
                durations.append(7500)
            if bits & 0x02:
                durations.append(10000)
            caps["frame_durations_us"] = durations
            preferred = [d for d, b in ((7500, 0x10), (10000, 0x20)) if bits & b]
            if preferred:
                caps["preferred_frame_duration_us"] = preferred
        elif kind == 0x03 and value:
            bits = value[0]
            caps["channel_counts"] = [n + 1 for n in range(8) if bits & (1 << n)]
        elif kind == 0x04 and len(value) >= 4:
            caps["octets_per_frame"] = {
                "min": _uint(value[0:2]),
                "max": _uint(value[2:4]),
            }
        elif kind == 0x05 and value:
            caps["max_codec_frames_per_sdu"] = value[0]
        else:
            caps.setdefault("other", []).append({"type": kind, "value": value.hex()})
    caps.setdefault("channel_counts", [1])  # default per BAP when absent
    caps.setdefault("max_codec_frames_per_sdu", 1)
    return caps


def codec_configuration(data: bytes) -> dict[str, Any]:
    """Codec_Specific_Configuration LTVs (Assigned Numbers 6.12.5)."""
    config: dict[str, Any] = {}
    for kind, value in ltv_items(data):
        if kind == 0x01 and value:
            config["sampling_frequency_hz"] = SAMPLING_FREQUENCY_VALUES.get(
                value[0], f"0x{value[0]:02x}"
            )
        elif kind == 0x02 and value:
            config["frame_duration_us"] = {0: 7500, 1: 10000}.get(
                value[0], f"0x{value[0]:02x}"
            )
        elif kind == 0x03 and len(value) >= 4:
            config["audio_channel_allocation"] = audio_locations(_uint(value[:4]))
        elif kind == 0x04 and len(value) >= 2:
            config["octets_per_codec_frame"] = _uint(value[:2])
        elif kind == 0x05 and value:
            config["codec_frames_per_sdu"] = value[0]
        else:
            config.setdefault("other", []).append({"type": kind, "value": value.hex()})
    return config


def metadata(data: bytes) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for kind, value in ltv_items(data):
        if kind == 0x01 and len(value) >= 2:  # Preferred Audio Contexts
            result["preferred_audio_contexts"] = context_names(_uint(value[:2]))
        elif kind == 0x02 and len(value) >= 2:  # Streaming Audio Contexts
            result["streaming_audio_contexts"] = context_names(_uint(value[:2]))
        else:
            result.setdefault("other", []).append({"type": kind, "value": value.hex()})
    return result


def pac_records(data: bytes) -> list[dict[str, Any]]:
    """Sink PAC / Source PAC characteristic value (PACS 3.1/3.3)."""
    records: list[dict[str, Any]] = []
    if not data:
        return records
    count = data[0]
    offset = 1
    for _ in range(count):
        if offset + 6 > len(data):
            break
        record = coding_format(data[offset : offset + 5])
        offset += 5
        caps_len = data[offset]
        caps_raw = data[offset + 1 : offset + 1 + caps_len]
        offset += 1 + caps_len
        meta_len = data[offset] if offset < len(data) else 0
        meta_raw = data[offset + 1 : offset + 1 + meta_len]
        offset += 1 + meta_len
        record["capabilities"] = codec_capabilities(caps_raw)
        record["capabilities_raw"] = caps_raw.hex()
        if meta_raw:
            record["metadata"] = metadata(meta_raw)
        records.append(record)
    return records


def audio_locations(bits: int) -> list[str]:
    if bits == 0:
        return ["MONO_AUDIO"]
    names = []
    for location in bap.AudioLocation:
        if location.value and bits & location.value:
            names.append(location.name or hex(location.value))
    return names


def context_names(bits: int) -> list[str]:
    return [
        context.name or hex(context.value)
        for context in bap.ContextType
        if context.value and bits & context.value
    ]


def audio_contexts(data: bytes) -> dict[str, list[str]]:
    """Available/Supported Audio Contexts: sink and source bitfields."""
    if len(data) < 4:
        return {"raw": [data.hex()]}
    sink, source = struct.unpack_from("<HH", data)
    return {"sink": context_names(sink), "source": context_names(source)}


def phy_names(bits: int) -> list[str]:
    return [name for bit, name in PHY_BITS.items() if bits & bit]


ASE_STATES = {
    0: "IDLE",
    1: "CODEC_CONFIGURED",
    2: "QOS_CONFIGURED",
    3: "ENABLING",
    4: "STREAMING",
    5: "DISABLING",
    6: "RELEASING",
}


def ase_state(data: bytes) -> dict[str, Any]:
    """Sink/Source ASE characteristic value (ASCS 4.1)."""
    if len(data) < 2:
        return {"raw": data.hex()}
    state = data[1]
    result: dict[str, Any] = {
        "ase_id": data[0],
        "state": ASE_STATES.get(state, f"0x{state:02x}"),
    }
    params = data[2:]
    if state == 1 and len(params) >= 23:
        framing, phy, rtn, max_latency = struct.unpack_from("<BBBH", params)
        delays = [_uint(params[5 + 3 * i : 8 + 3 * i]) for i in range(4)]
        result.update(
            {
                "framing": "unframed_supported" if framing == 0 else "unframed_not_supported",
                "preferred_phy": phy_names(phy),
                "preferred_retransmission_number": rtn,
                "max_transport_latency_ms": max_latency,
                "presentation_delay_min_us": delays[0],
                "presentation_delay_max_us": delays[1],
                "preferred_presentation_delay_min_us": delays[2],
                "preferred_presentation_delay_max_us": delays[3],
            }
        )
        rest = params[17:]
        if len(rest) >= 6:
            result["codec"] = coding_format(rest[:5])
            config_len = rest[5]
            result["codec_configuration"] = codec_configuration(
                rest[6 : 6 + config_len]
            )
    elif state == 2 and len(params) >= 15:
        cig_id, cis_id = params[0], params[1]
        sdu_interval = _uint(params[2:5])
        framing, phy, max_sdu, rtn, max_latency = struct.unpack_from(
            "<BBHBH", params, 5
        )
        result.update(
            {
                "cig_id": cig_id,
                "cis_id": cis_id,
                "sdu_interval_us": sdu_interval,
                "framing": framing,
                "phy": phy_names(phy),
                "max_sdu": max_sdu,
                "retransmission_number": rtn,
                "max_transport_latency_ms": max_latency,
                "presentation_delay_us": _uint(params[12:15]),
            }
        )
    elif state in (3, 4, 5) and len(params) >= 3:
        result.update(
            {
                "cig_id": params[0],
                "cis_id": params[1],
                "metadata": metadata(params[3 : 3 + params[2]]),
            }
        )
    elif params:
        result["raw_parameters"] = params.hex()
    return result


ASE_RESPONSE_CODES = {
    0x00: "success",
    0x01: "unsupported_opcode",
    0x02: "invalid_length",
    0x03: "invalid_ase_id",
    0x04: "invalid_ase_state_machine_transition",
    0x05: "invalid_ase_direction",
    0x06: "unsupported_audio_capabilities",
    0x07: "unsupported_configuration_parameter_value",
    0x08: "rejected_configuration_parameter_value",
    0x09: "invalid_configuration_parameter_value",
    0x0A: "unsupported_metadata",
    0x0B: "rejected_metadata",
    0x0C: "invalid_metadata",
    0x0D: "insufficient_resources",
    0x0E: "unspecified_error",
}


def ase_control_point_response(data: bytes) -> dict[str, Any]:
    """ASE Control Point notification (ASCS 4.2)."""
    if len(data) < 2:
        return {"raw": data.hex()}
    result: dict[str, Any] = {"opcode": data[0], "responses": []}
    count = data[1]
    for i in range(count):
        entry = data[2 + 3 * i : 5 + 3 * i]
        if len(entry) < 3:
            break
        result["responses"].append(
            {
                "ase_id": entry[0],
                "code": ASE_RESPONSE_CODES.get(entry[1], f"0x{entry[1]:02x}"),
                "reason": entry[2],
            }
        )
    return result


def rsi_matches(sirk: bytes, rsi: bytes) -> bool:
    """True if the Resolvable Set Identifier (6 bytes, as in the AD) is from this set."""
    if len(rsi) != 6 or len(sirk) != 16:
        return False
    return csip.sih(sirk, rsi[3:]) == rsi[:3]


@dataclasses.dataclass(frozen=True)
class Lc3Setting:
    """A BAP 1.0.1 Table 3.11 codec configuration setting."""

    name: str
    sampling_frequency_hz: int
    frame_duration_us: int
    octets_per_codec_frame: int


BAP_LC3_SETTINGS = [
    Lc3Setting("16_1", 16000, 7500, 30),
    Lc3Setting("16_2", 16000, 10000, 40),
    Lc3Setting("24_1", 24000, 7500, 45),
    Lc3Setting("24_2", 24000, 10000, 60),
    Lc3Setting("32_1", 32000, 7500, 60),
    Lc3Setting("32_2", 32000, 10000, 80),
    Lc3Setting("48_1", 48000, 7500, 75),
    Lc3Setting("48_2", 48000, 10000, 100),
    Lc3Setting("48_3", 48000, 7500, 90),
    Lc3Setting("48_4", 48000, 10000, 120),
    Lc3Setting("48_5", 48000, 7500, 117),
    Lc3Setting("48_6", 48000, 10000, 155),
]


def probe_settings(records: list[dict[str, Any]]) -> list[Lc3Setting]:
    """One BAP setting per (sampling frequency, frame duration) the LC3 PAC
    records allow, the largest octet count that fits."""
    chosen: dict[tuple[int, int], Lc3Setting] = {}
    for record in records:
        if record.get("codec") != "LC3":
            continue
        caps = record.get("capabilities", {})
        rates = set(caps.get("sampling_frequencies_hz", []))
        durations = set(caps.get("frame_durations_us", []))
        octets = caps.get("octets_per_frame", {"min": 0, "max": 0xFFFF})
        for setting in BAP_LC3_SETTINGS:
            if (
                setting.sampling_frequency_hz in rates
                and setting.frame_duration_us in durations
                and octets["min"] <= setting.octets_per_codec_frame <= octets["max"]
            ):
                key = (setting.sampling_frequency_hz, setting.frame_duration_us)
                best = chosen.get(key)
                if best is None or setting.octets_per_codec_frame > best.octets_per_codec_frame:
                    chosen[key] = setting
    return sorted(chosen.values(), key=lambda s: (s.sampling_frequency_hz, s.frame_duration_us))


def setting_fits(setting: Lc3Setting, records: list[dict[str, Any]]) -> bool:
    """One of these Sink PAC records takes `setting` (rate, frame duration
    and octets per frame)."""
    for record in records:
        if record.get("codec") != "LC3":
            continue
        caps = record.get("capabilities", {})
        octets = caps.get("octets_per_frame", {"min": 0, "max": 0xFFFF})
        if (setting.sampling_frequency_hz in caps.get("sampling_frequencies_hz", [])
                and setting.frame_duration_us in caps.get("frame_durations_us", [])
                and octets["min"] <= setting.octets_per_codec_frame <= octets["max"]):
            return True
    return False


def choose_setting(wanted: Lc3Setting, devices: list[list[dict[str, Any]]]) -> Lc3Setting | None:
    """The BAP setting to send to headphones whose devices (one earbud each,
    or one headset) have these Sink PAC records: `wanted` if all of them take
    it, else the best one they all take: highest sampling rate, then
    `wanted`'s frame duration, then most octets. None if they share none.

    The AZ100 takes every 48 kHz setting; other headphones may take only
    10 ms frames, or fewer octets, or lower rates (BAP requires only 16_2
    and 24_2 of a sink)."""
    if all(setting_fits(wanted, records) for records in devices):
        return wanted
    shared = [s for s in BAP_LC3_SETTINGS if all(setting_fits(s, records) for records in devices)]
    if not shared:
        return None
    return max(shared, key=lambda s: (s.sampling_frequency_hz,
                                      s.frame_duration_us == wanted.frame_duration_us,
                                      s.octets_per_codec_frame))


def describe_lc3(records: list[dict[str, Any]]) -> str:
    """Sink PAC records in one line for the log (bug reports): rates, frame
    durations, octets, channels per record."""
    parts = []
    for record in records:
        caps = record.get("capabilities", {})
        if record.get("codec") != "LC3":
            parts.append(str(record.get("codec", "?")))
            continue
        rates = "/".join(str(hz // 1000) for hz in caps.get("sampling_frequencies_hz", []))
        frames = "/".join(f"{us / 1000:g}" for us in caps.get("frame_durations_us", []))
        octets = caps.get("octets_per_frame", {})
        parts.append(f"LC3 {rates} kHz, {frames} ms, {octets.get('min', '?')}-{octets.get('max', '?')} B, "
                     f"{'/'.join(str(n) for n in caps.get('channel_counts', [1]))} ch")
    return "; ".join(parts) or "no records"


def codec_config_for(setting: Lc3Setting, allocation: int) -> bap.CodecSpecificConfiguration:
    return bap.CodecSpecificConfiguration(
        sampling_frequency=bap.SamplingFrequency.from_hz(setting.sampling_frequency_hz),
        frame_duration=(
            bap.FrameDuration.DURATION_7500_US
            if setting.frame_duration_us == 7500
            else bap.FrameDuration.DURATION_10000_US
        ),
        audio_channel_allocation=bap.AudioLocation(allocation),
        octets_per_codec_frame=setting.octets_per_codec_frame,
        codec_frames_per_sdu=1,
    )
