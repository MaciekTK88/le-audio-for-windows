"""Load firmware into the Intel card (RAM only) and report what it supports for LE Audio.

Steps:
  1. Check that Windows has WinUSB on the present card (cards.KNOWN: USB
     8087:0033 AX211; experimental: 8087:0032 AX210, 8087:0036 BE200), read-only.
  2. Open the card with Bumble and read Intel's version info: mode, hardware
     variant, CNVI/CNVR and so the firmware file name.
  3. Unless --no-load: load ibt-<CNVI>-<CNVR>.sfi/.ddc from firmware/ into RAM.
  4. Reset and read standard HCI info: version, LE features, supported
     commands, buffer sizes, HCI round-trip time.
  5. Check the stage 1 criterion (CIS central and the ISO commands), print a
     summary and save a JSON report in reports/.

Exit codes: 0 criterion met, 1 criterion not met, 2 setup problem (driver,
USB, timeout), 3 firmware cannot be loaded (missing file, unsupported variant).
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import enum
import json
import logging
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import usb1
from bumble import hci
from bumble.company_ids import COMPANY_IDENTIFIERS
from bumble.core import name_or_number
from bumble.drivers import intel
from bumble.host import Host
from bumble.transport import open_transport
from bumble.transport.common import TransportInitError

from leaudio import cards, driver_check
from leaudio.intel_card import (
    ReportingIntelDriver,
    firmware_base_name,
    loading_problems,
)
from leaudio.paths import (
    FIRMWARE_DIR,
    REPORTS_DIR,
    use_project_firmware_dir,
)

logger = logging.getLogger(__name__)

EXIT_PASSED = 0
EXIT_CRITERION_FAILED = 1
EXIT_SETUP = 2
EXIT_FIRMWARE = 3

INFO_TIMEOUT = 10.0
LOAD_TIMEOUT = 90.0
RESET_TIMEOUT = 20.0

# Commands a CIS central needs (Core 5.2+, Vol 4 Part E 7.8.97-7.8.115).
REQUIRED_COMMANDS = {
    "LE Read Buffer Size v2": hci.HCI_LE_READ_BUFFER_SIZE_V2_COMMAND,
    "LE Set CIG Parameters": hci.HCI_LE_SET_CIG_PARAMETERS_COMMAND,
    "LE Create CIS": hci.HCI_LE_CREATE_CIS_COMMAND,
    "LE Remove CIG": hci.HCI_LE_REMOVE_CIG_COMMAND,
    "LE Setup ISO Data Path": hci.HCI_LE_SETUP_ISO_DATA_PATH_COMMAND,
    "LE Set Host Feature": hci.HCI_LE_SET_HOST_FEATURE_COMMAND,
}
# Useful later (sync, link quality, tests) but not part of the criterion.
OPTIONAL_COMMANDS = {
    "LE Read ISO TX Sync": hci.HCI_LE_READ_ISO_TX_SYNC_COMMAND,
    "LE Read ISO Link Quality": hci.HCI_LE_READ_ISO_LINK_QUALITY_COMMAND,
    "LE Set CIG Parameters Test": hci.HCI_LE_SET_CIG_PARAMETERS_TEST_COMMAND,
    "LE ISO Transmit Test": hci.HCI_LE_ISO_TRANSMIT_TEST_COMMAND,
    "LE Set PHY": hci.HCI_LE_SET_PHY_COMMAND,
}
OPTIONAL_LE_FEATURES = (
    hci.LeFeature.LE_2M_PHY,
    hci.LeFeature.LE_DATA_PACKET_LENGTH_EXTENSION,
    hci.LeFeature.LE_EXTENDED_ADVERTISING,
    hci.LeFeature.ISOCHRONOUS_BROADCASTER,
    hci.LeFeature.LE_POWER_CONTROL_REQUEST,
)


class CardInfoError(Exception):
    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


# -----------------------------------------------------------------------------
# Intel version info
# -----------------------------------------------------------------------------
def jsonable(value: Any) -> Any:
    """Turn Bumble values (enums, dataclasses, addresses, bytes) into JSON data."""
    if isinstance(value, enum.Enum):
        return {"name": value.name, "value": value.value}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, hci.Address):
        return value.to_string(False)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    return value


def describe_intel_info(info: dict[intel.ValueType, Any]) -> dict[str, Any]:
    described: dict[str, Any] = {
        key.name.lower(): jsonable(value) for key, value in info.items()
    }
    base = firmware_base_name(info)
    described["firmware_base_name"] = base
    if base is not None:
        described["firmware_files_present"] = {
            ext: (FIRMWARE_DIR / f"{base}.{ext}").is_file() for ext in ("sfi", "ddc")
        }
    return described


# -----------------------------------------------------------------------------
# Standard HCI capabilities
# -----------------------------------------------------------------------------
async def _optional(
    target: dict[str, Any], key: str, read: Callable[[], Awaitable[Any]]
) -> None:
    """Store read()'s result under key, or the error, without stopping."""
    try:
        target[key] = await read()
    except Exception as error:  # noqa: BLE001 - one bad command must not stop the report
        logger.debug("reading %s failed", key, exc_info=True)
        target[key] = {"error": repr(error)}


async def measure_hci_latency(host: Host, count: int) -> dict[str, Any]:
    """Round trip of a trivial HCI command, i.e. the USB + controller overhead."""
    samples: list[float] = []
    # One extra probe first, ignored, to warm up the transport.
    for index in range(count + 1):
        start = time.perf_counter()
        await host.send_sync_command(hci.HCI_Read_Local_Version_Information_Command())
        if index:
            samples.append((time.perf_counter() - start) * 1000)
    return {
        "command": "HCI_Read_Local_Version_Information",
        "count": len(samples),
        "min_ms": round(min(samples), 3),
        "median_ms": round(statistics.median(samples), 3),
        "mean_ms": round(statistics.fmean(samples), 3),
        "max_ms": round(max(samples), 3),
    }


async def read_capabilities(host: Host, latency_probes: int = 20) -> dict[str, Any]:
    """Read what the controller supports. Host.reset() must have run already."""
    caps: dict[str, Any] = {}

    version = host.local_version
    if version is not None:
        caps["version"] = {
            "hci_version": hci.SpecificationVersion(version.hci_version).name,
            "hci_version_value": int(version.hci_version),
            "hci_subversion": f"0x{version.hci_subversion:04x}",
            "lmp_version": hci.SpecificationVersion(version.lmp_version).name,
            "lmp_version_value": int(version.lmp_version),
            "lmp_subversion": f"0x{version.lmp_subversion:04x}",
            "manufacturer": name_or_number(
                COMPANY_IDENTIFIERS, version.company_identifier
            ),
        }

    if host.supports_command(hci.HCI_READ_BD_ADDR_COMMAND):

        async def bd_addr() -> str:
            response = await host.send_sync_command(hci.HCI_Read_BD_ADDR_Command())
            return response.bd_addr.to_string(False)

        await _optional(caps, "bd_addr", bd_addr)

    caps["le_features"] = [feature.name for feature in host.supported_le_features]
    caps["supported_commands"] = sorted(
        hci.HCI_Command.command_name(op_code) for op_code in host.supported_commands
    )

    buffers: dict[str, Any] = {}
    if host.supports_command(hci.HCI_READ_BUFFER_SIZE_COMMAND):

        async def acl() -> dict[str, int]:
            r = await host.send_sync_command(hci.HCI_Read_Buffer_Size_Command())
            return {
                "packets": r.hc_total_num_acl_data_packets,
                "packet_length": r.hc_acl_data_packet_length,
            }

        await _optional(buffers, "acl", acl)
    if host.supports_command(hci.HCI_LE_READ_BUFFER_SIZE_V2_COMMAND):

        async def le_v2() -> dict[str, dict[str, int]]:
            r = await host.send_sync_command(hci.HCI_LE_Read_Buffer_Size_V2_Command())
            return {
                "le_acl": {
                    "packets": r.total_num_le_acl_data_packets,
                    "packet_length": r.le_acl_data_packet_length,
                },
                "iso": {
                    "packets": r.total_num_iso_data_packets,
                    "packet_length": r.iso_data_packet_length,
                },
            }

        result: dict[str, Any] = {}
        await _optional(result, "v2", le_v2)
        if "error" in result["v2"]:
            buffers["le_v2_error"] = result["v2"]["error"]
        else:
            buffers.update(result["v2"])
    caps["buffers"] = buffers

    if host.supports_command(hci.HCI_LE_READ_MAXIMUM_DATA_LENGTH_COMMAND):

        async def max_data_length() -> dict[str, int]:
            r = await host.send_sync_command(
                hci.HCI_LE_Read_Maximum_Data_Length_Command()
            )
            return {
                "tx_octets": r.supported_max_tx_octets,
                "tx_time_us": r.supported_max_tx_time,
                "rx_octets": r.supported_max_rx_octets,
                "rx_time_us": r.supported_max_rx_time,
            }

        await _optional(caps, "le_max_data_length", max_data_length)

    if host.supports_command(
        hci.HCI_LE_READ_MINIMUM_SUPPORTED_CONNECTION_INTERVAL_COMMAND
    ):

        async def min_interval() -> dict[str, Any]:
            r = await host.send_sync_command(
                hci.HCI_LE_Read_Minimum_Supported_Connection_Interval_Command()
            )
            return {
                "minimum_us": r.minimum_supported_connection_interval * 125,
                "groups_us": [
                    {
                        "min": r.group_min[i] * 125,
                        "max": r.group_max[i] * 125,
                        "stride": r.group_stride[i] * 125,
                    }
                    for i in range(len(r.group_min))
                ],
            }

        await _optional(caps, "le_min_connection_interval", min_interval)

    caps["advertising"] = {
        "supported_sets": host.number_of_supported_advertising_sets,
        "maximum_data_length": host.maximum_advertising_data_length,
    }

    if host.supports_command(hci.HCI_Read_Local_Supported_Codecs_V2_Command.op_code):

        async def codecs() -> dict[str, Any]:
            r = await host.send_sync_command(
                hci.HCI_Read_Local_Supported_Codecs_V2_Command()
            )
            return {
                "standard": [
                    {"codec": codec.name, "transport": jsonable(transport)}
                    for codec, transport in zip(
                        r.standard_codec_ids, r.standard_codec_transports
                    )
                ],
                "vendor_specific": [
                    f"0x{codec:08x}" for codec in r.vendor_specific_codec_ids
                ],
            }

        await _optional(caps, "codecs_v2", codecs)

    if latency_probes > 0:
        await _optional(
            caps, "hci_round_trip", lambda: measure_hci_latency(host, latency_probes)
        )
    return caps


# -----------------------------------------------------------------------------
# Stage 1 criterion
# -----------------------------------------------------------------------------
@dataclasses.dataclass
class Check:
    name: str
    ok: bool
    required: bool
    detail: str = ""


def evaluate(caps: dict[str, Any]) -> list[Check]:
    """Stage 1 criterion: the card can be the central of CIS streams."""
    checks: list[Check] = []
    version = caps.get("version", {})
    hci_version = version.get("hci_version_value", 0)
    checks.append(
        Check(
            "HCI version 5.2 or newer (needed for ISO)",
            hci_version >= hci.HCI_VERSION_BLUETOOTH_CORE_5_2,
            True,
            version.get("hci_version", "unknown"),
        )
    )

    features = set(caps.get("le_features", []))
    cis_central = hci.LeFeature.CONNECTED_ISOCHRONOUS_STREAM_CENTRAL.name
    checks.append(
        Check("LE feature: CIS central", cis_central in features, True, cis_central)
    )

    commands = set(caps.get("supported_commands", []))
    for label, op_code in REQUIRED_COMMANDS.items():
        name = hci.HCI_Command.command_name(op_code)
        checks.append(Check(f"Command: {label}", name in commands, True, name))

    iso = caps.get("buffers", {}).get("iso", {})
    iso_packets = iso.get("packets", 0)
    iso_length = iso.get("packet_length", 0)
    checks.append(
        Check(
            "ISO data buffers in the controller",
            iso_packets > 0 and iso_length > 0,
            True,
            f"{iso_packets} x {iso_length} bytes",
        )
    )

    for feature in OPTIONAL_LE_FEATURES:
        checks.append(
            Check(f"LE feature: {feature.name}", feature.name in features, False)
        )
    for label, op_code in OPTIONAL_COMMANDS.items():
        name = hci.HCI_Command.command_name(op_code)
        checks.append(Check(f"Command: {label}", name in commands, False, name))
    return checks


def criterion_met(checks: list[Check]) -> bool:
    return all(check.ok for check in checks if check.required)


# -----------------------------------------------------------------------------
# Output
# -----------------------------------------------------------------------------
def print_intel_info(title: str, described: dict[str, Any]) -> None:
    print(f"\n{title}")
    mode = described.get("current_mode_of_operation", {})
    print(f"  mode:            {mode.get('name', 'unknown')}")
    hardware = described.get("hardware_info")
    if hardware:
        variant = hardware["variant"]
        print(
            f"  hardware:        platform 0x{hardware['platform']['value']:02X}, "
            f"variant 0x{variant['value']:02X} ({variant['name']})"
        )
    base = described.get("firmware_base_name")
    if base:
        present = described.get("firmware_files_present", {})
        state = ", ".join(
            f".{ext} {'present' if ok else 'MISSING'}" for ext, ok in present.items()
        )
        print(f"  firmware:        {base} ({state} in firmware/)")
    engine = described.get("secure_boot_engine_type")
    if engine is not None:
        names = {0: "RSA", 1: "ECDSA"}
        print(f"  secure boot:     {names.get(engine, engine)}")
    build = described.get("firmware_build")
    if build:
        ts = build["timestamp"]
        print(
            f"  firmware build:  {build['build_number']} "
            f"(week {ts['week']}, year {ts['year']})"
        )


def print_capabilities(caps: dict[str, Any]) -> None:
    print("\nController")
    version = caps.get("version", {})
    print(
        f"  HCI:             {version.get('hci_version')} "
        f"(subversion {version.get('hci_subversion')}), "
        f"LMP {version.get('lmp_version')} ({version.get('lmp_subversion')})"
    )
    print(f"  manufacturer:    {version.get('manufacturer')}")
    buffers = caps.get("buffers", {})
    for key, label in (("acl", "ACL"), ("le_acl", "LE ACL"), ("iso", "ISO")):
        if key in buffers and "error" not in buffers[key]:
            b = buffers[key]
            print(f"  {label + ' buffers:':<17}{b['packets']} x {b['packet_length']} bytes")
    interval = caps.get("le_min_connection_interval")
    if interval and "error" not in interval:
        print(f"  min conn. int.:  {interval['minimum_us']} us")
    rtt = caps.get("hci_round_trip")
    if rtt and "error" not in rtt:
        print(
            f"  HCI round trip:  median {rtt['median_ms']} ms "
            f"(min {rtt['min_ms']}, max {rtt['max_ms']}, n={rtt['count']})"
        )


def print_checks(checks: list[Check]) -> None:
    print("\nStage 1 criterion (CIS central)")
    for check in checks:
        if check.required:
            mark = " OK " if check.ok else "FAIL"
        else:
            mark = " yes" if check.ok else " no "
        detail = f"  [{check.detail}]" if check.detail and check.required else ""
        print(f"  [{mark}] {check.name}{detail}")


def save_report(report: dict[str, Any], reports_dir: Path) -> Path:
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = reports_dir / f"card-info-{stamp}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return path


# -----------------------------------------------------------------------------
# Main flow
# -----------------------------------------------------------------------------
async def _with_timeout(awaitable: Awaitable[Any], seconds: float, what: str) -> Any:
    try:
        return await asyncio.wait_for(awaitable, seconds)
    except asyncio.TimeoutError:
        raise CardInfoError(
            f"Timed out after {seconds:.0f} s while {what}. Restart the computer "
            "to reset the card, then try again.",
            EXIT_SETUP,
        ) from None


async def collect(args: argparse.Namespace, report: dict[str, Any]) -> int:
    use_project_firmware_dir()
    extra_variants = set(args.allow_variant or [])

    state = driver_check.CardDriverState(driver_check.UNKNOWN, [], "not asked (--skip-driver-check)")
    if not args.skip_driver_check:
        state = driver_check.read_state()
        report["windows_driver"] = jsonable(state)
        if state.kind not in (driver_check.WINUSB, driver_check.UNKNOWN):
            raise CardInfoError(driver_check.describe(state), EXIT_SETUP)
    name = args.transport or driver_check.card_transport(state)
    report["transport"] = name
    if state.card is not None:
        report["card"] = state.card.label
        print(f"Card: {state.card.label}")

    try:
        transport = await open_transport(name)
    except (TransportInitError, usb1.USBError, ValueError) as error:
        raise CardInfoError(
            f"Could not open {name}: {error!r}\n"
            "Check that the card uses WinUSB (leaudio-check-driver) and that no "
            "other program (another session, bumble-* tool) holds it.",
            EXIT_SETUP,
        ) from error

    async with transport:
        host = Host(transport.source, transport.sink)
        driver = ReportingIntelDriver(host, extra_variants, transport.source)

        await _with_timeout(
            driver.read_device_info(), INFO_TIMEOUT, "reading Intel version info"
        )
        before = driver.raw_info
        report["intel_before"] = describe_intel_info(before)
        print_intel_info("Intel version info (before loading)", report["intel_before"])

        mode = before.get(intel.ValueType.CURRENT_MODE_OF_OPERATION)
        if mode != intel.ModeOfOperation.OPERATIONAL:
            if not args.load:
                print("\nThe card is in its bootloader and --no-load was given; stopping.")
                return EXIT_PASSED
            problems = loading_problems(before, extra_variants)
            if problems:
                raise CardInfoError("\n".join(problems), EXIT_FIRMWARE)
            print(f"\nLoading {firmware_base_name(before)} into the card's RAM...")
            started = time.perf_counter()
            await _with_timeout(driver.load_firmware(), LOAD_TIMEOUT, "loading firmware")
            report["firmware_load_seconds"] = round(time.perf_counter() - started, 2)
            await _with_timeout(
                driver.read_device_info(), INFO_TIMEOUT, "reading version info after loading"
            )
            report["intel_after"] = describe_intel_info(driver.raw_info)
            print_intel_info("Intel version info (after loading)", report["intel_after"])
            mode = driver.raw_info.get(intel.ValueType.CURRENT_MODE_OF_OPERATION)
            if mode != intel.ModeOfOperation.OPERATIONAL:
                raise CardInfoError(
                    "Firmware was sent but the card is not in operational mode.",
                    EXIT_FIRMWARE,
                )
        else:
            print(
                "\nFirmware is already running (loaded since the last restart by the "
                "Intel Windows driver or an earlier run); not loading."
            )

        await _with_timeout(
            host.reset(driver_factory=None), RESET_TIMEOUT, "resetting the controller"
        )
        caps = await _with_timeout(
            read_capabilities(host, args.latency_probes),
            RESET_TIMEOUT + args.latency_probes,
            "reading controller capabilities",
        )

    report["capabilities"] = caps
    checks = evaluate(caps)
    passed = criterion_met(checks)
    report["checks"] = [dataclasses.asdict(check) for check in checks]
    report["stage1_criterion_met"] = passed

    print_capabilities(caps)
    print_checks(checks)
    if passed:
        print("\nResult: PASS. The card can be the central of CIS streams.")
    else:
        print("\nResult: FAIL. See the failed checks above.")
    return EXIT_PASSED if passed else EXIT_CRITERION_FAILED


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Load firmware into the Intel card (RAM only) and report its LE Audio support."
    )
    parser.add_argument(
        "--transport",
        default=None,
        help="Bumble transport (default: the present card's, e.g. usb:8087:0033; "
        f"{cards.DEFAULT.transport} if Windows is not asked)",
    )
    parser.add_argument(
        "--no-load",
        dest="load",
        action="store_false",
        help="only read Intel version info, do not load firmware",
    )
    parser.add_argument(
        "--allow-variant",
        action="append",
        type=lambda text: int(text, 0),
        metavar="0xNN",
        help="let this hardware variant through Bumble's check (repeatable)",
    )
    parser.add_argument(
        "--latency-probes",
        type=int,
        default=20,
        metavar="N",
        help="HCI round-trip probes (default: 20, 0 to skip)",
    )
    parser.add_argument(
        "--skip-driver-check",
        action="store_true",
        help="do not ask Windows which driver the card uses",
    )
    parser.add_argument(
        "--reports-dir", type=Path, default=REPORTS_DIR, help="default: reports/"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    report: dict[str, Any] = {
        "tool": "leaudio-card-info",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "transport": args.transport,
        "firmware_dir": str(FIRMWARE_DIR),
    }
    try:
        exit_code = asyncio.run(collect(args, report))
    except CardInfoError as error:
        print(f"\n{error}", file=sys.stderr)
        report["error"] = str(error)
        exit_code = error.exit_code
    except KeyboardInterrupt:
        exit_code = EXIT_SETUP
        report["error"] = "interrupted"
    report["exit_code"] = exit_code
    path = save_report(report, args.reports_dir)
    print(f"\nReport: {path}")
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
