import asyncio
import struct

import pytest
from bumble import hci
from bumble.controller import Controller
from bumble.drivers import intel
from bumble.host import Host
from bumble.transport.common import AsyncPipeSink

from leaudio import card_info


def tlv(value_type: int, value: bytes) -> bytes:
    return bytes([value_type, len(value)]) + value


def intel_version_tlv(
    cnvi_raw: int = 0x400,  # decodes to 0x0040
    cnvr_raw: int = 0x410,  # decodes to 0x0041
    variant: int = 0x19,
    mode: int = intel.ModeOfOperation.BOOTLOADER,
) -> dict:
    data = (
        tlv(0x10, struct.pack("<I", cnvi_raw))
        + tlv(0x11, struct.pack("<I", cnvr_raw))
        + tlv(0x12, struct.pack("<I", (variant << 16) | (0x37 << 8)))
        + tlv(0x1C, bytes([mode]))
        + tlv(0x2F, bytes([intel.SecureBootEngineType.ECDSA]))
        + tlv(0x30, bytes.fromhex("aabbccddeeff"))
    )
    return dict(intel._parse_tlv(data))


def test_firmware_name_from_tlv():
    info = intel_version_tlv()
    assert card_info.firmware_base_name(info) == "ibt-0040-0041"
    info = intel_version_tlv(cnvi_raw=0x401)
    assert card_info.firmware_base_name(info) == "ibt-1040-0041"


def test_describe_is_json_friendly(tmp_path, monkeypatch):
    monkeypatch.setattr(card_info, "FIRMWARE_DIR", tmp_path)
    (tmp_path / "ibt-0040-0041.sfi").write_bytes(b"x")
    described = card_info.describe_intel_info(intel_version_tlv())
    assert described["hardware_info"]["variant"]["value"] == 0x19
    assert described["current_mode_of_operation"]["name"] == "BOOTLOADER"
    assert described["firmware_base_name"] == "ibt-0040-0041"
    assert described["firmware_files_present"] == {"sfi": True, "ddc": False}


def test_loading_problems(tmp_path):
    info = intel_version_tlv(variant=0x19)
    problems = card_info.loading_problems(info, set(), tmp_path)
    assert len(problems) == 1 and "ibt-0040-0041.sfi" in problems[0]

    (tmp_path / "ibt-0040-0041.sfi").write_bytes(b"x")
    assert card_info.loading_problems(info, set(), tmp_path) == []

    unknown = intel_version_tlv(variant=0x18)
    problems = card_info.loading_problems(unknown, set(), tmp_path)
    assert len(problems) == 1 and "--allow-variant 0x18" in problems[0]
    assert card_info.loading_problems(unknown, {0x18}, tmp_path) == []


async def test_driver_lets_allowed_variant_through(monkeypatch):
    raw = intel_version_tlv(variant=0x18)

    async def fake_read(self):
        return dict(raw)

    monkeypatch.setattr(intel.Driver, "read_device_info", fake_read)

    class FakeHost:
        hci_metadata: dict = {}

    driver = card_info.ReportingIntelDriver(FakeHost(), {0x18})
    seen = await driver.read_device_info()
    assert seen[intel.ValueType.HARDWARE_INFO].variant == intel.HardwareVariant.GARFIELD_PEAK
    # The report keeps the real value.
    assert int(driver.raw_info[intel.ValueType.HARDWARE_INFO].variant) == 0x18

    strict = card_info.ReportingIntelDriver(FakeHost(), set())
    seen = await strict.read_device_info()
    assert int(seen[intel.ValueType.HARDWARE_INFO].variant) == 0x18


async def read_from_virtual_controller(controller: Controller) -> dict:
    host = Host(controller, AsyncPipeSink(controller))
    await asyncio.wait_for(host.reset(driver_factory=None), 5)
    return await asyncio.wait_for(card_info.read_capabilities(host, 3), 10)


async def test_virtual_controller_without_iso_fails_criterion():
    caps = await read_from_virtual_controller(Controller("C"))
    checks = card_info.evaluate(caps)
    assert not card_info.criterion_met(checks)
    failed = {c.name for c in checks if c.required and not c.ok}
    assert "LE feature: CIS central" in failed
    assert caps["hci_round_trip"]["count"] == 3


async def test_virtual_controller_with_cis_central_passes():
    controller = Controller("C")
    controller.hci_version = hci.HCI_VERSION_BLUETOOTH_CORE_5_4
    controller.le_features |= hci.LeFeatureMask.CONNECTED_ISOCHRONOUS_STREAM_CENTRAL
    controller.supported_commands = set(controller.supported_commands) | set(
        card_info.REQUIRED_COMMANDS.values()
    )
    caps = await read_from_virtual_controller(controller)
    checks = card_info.evaluate(caps)
    assert card_info.criterion_met(checks), [c for c in checks if c.required and not c.ok]
    assert caps["buffers"]["iso"] == {"packets": 64, "packet_length": 960}
    assert caps["version"]["hci_version"] == "BLUETOOTH_CORE_5_4"


def test_evaluate_on_empty_report_fails():
    checks = card_info.evaluate({})
    assert not card_info.criterion_met(checks)


@pytest.mark.parametrize("args", [[], ["--no-load", "--allow-variant", "0x18"]])
def test_parse_args(args):
    parsed = card_info.parse_args(args)
    assert parsed.transport is None  # the present card's, found at run time (driver_check.card_transport)
    assert card_info.parse_args(["--transport", "usb:8087:0036"]).transport == "usb:8087:0036"
    if "--allow-variant" in args:
        assert parsed.allow_variant == [0x18] and parsed.load is False
