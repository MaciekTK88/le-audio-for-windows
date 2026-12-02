"""Loading firmware into the Intel card with Bumble, plus a workaround for a Bumble bug.

Found and tested on the AX211. Nothing here depends on the card model: Linux
btusb treats bulk data as events in bootloader mode for every Intel card of
this generation (AX210, AX211, BE200 all use `btusb_recv_bulk_intel`), and
Bumble's driver takes the firmware name from the card (ibt-<CNVI>-<CNVR>).
On the AX210 and BE200 it is untested (docs/FINDINGS.md, 2026-12-02).

The bug (Bumble c58b8f6, present since e44eaf2 on 2026-06-03): in bootloader
mode the Intel card answers each Secure Send command with an HCI Command
Complete event on the *bulk* endpoint, i.e. the ACL data channel. Bumble's
UsbPacketSource rebuilds ACL packets from bulk data using the 2-byte ACL length
field at offset 2. For the 6-byte event `0E 04 01 09 FC 00` those bytes are
`01 09`, so the splitter waits for a 2305-byte "ACL packet" that never comes and
the driver never sees the reply. Firmware loading then hangs after the first
chunk. Linux btusb special-cases this (events on bulk in bootloader mode).

Workaround: while firmware is loading, hand every bulk transfer to the host as
is, and turn off ACL poll-sync deferral (nothing to order in the bootloader).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from bumble import hci
from bumble.drivers import intel
from bumble.host import Host

from leaudio.paths import FIRMWARE_DIR

logger = logging.getLogger(__name__)

# Same list as the check in bumble.drivers.intel.Driver.load_firmware.
BUMBLE_VARIANTS = frozenset(
    {
        intel.HardwareVariant.TYPHOON_PEAK,
        intel.HardwareVariant.GARFIELD_PEAK,
        intel.HardwareVariant.GALE_PEAK,
    }
)


def firmware_base_name(info: dict[intel.ValueType, Any]) -> str | None:
    cnvi = info.get(intel.ValueType.CNVI)
    cnvr = info.get(intel.ValueType.CNVR)
    if cnvi is None or cnvr is None:
        return None
    # Bumble formats with upper-case hex; linux-firmware names are lower case.
    # Windows file names are case-insensitive, so both find the same file.
    return f"ibt-{cnvi:04x}-{cnvr:04x}"


def summary(info: dict[intel.ValueType, Any]) -> str:
    """One log line about the card: what a tester of a new card model needs
    to see (and what decides whether Bumble can load its firmware)."""
    mode = info.get(intel.ValueType.CURRENT_MODE_OF_OPERATION)
    hardware = info.get(intel.ValueType.HARDWARE_INFO)
    engine = info.get(intel.ValueType.SECURE_BOOT_ENGINE_TYPE)
    parts = [f"mode {getattr(mode, 'name', mode)}"]
    if hardware is not None:
        parts.append(f"platform 0x{int(hardware.platform):02X}, variant 0x{int(hardware.variant):02X}")
    parts.append(f"firmware {firmware_base_name(info) or 'unknown (no CNVI/CNVR)'}")
    if engine is not None:
        parts.append(f"secure boot {getattr(engine, 'name', engine)}")
    return ", ".join(parts)


def loading_problems(
    info: dict[intel.ValueType, Any],
    extra_variants: set[int],
    firmware_dir: Path = FIRMWARE_DIR,
) -> list[str]:
    """Reasons why Bumble's driver would refuse or fail to load firmware."""
    problems: list[str] = []
    hardware = info.get(intel.ValueType.HARDWARE_INFO)
    if hardware is None:
        problems.append("The card did not report HARDWARE_INFO.")
    else:
        if hardware.platform != intel.HardwarePlatform.INTEL_37:
            problems.append(
                f"Hardware platform 0x{int(hardware.platform):02X} is not 0x37; "
                "Bumble's driver does not support it."
            )
        variant = int(hardware.variant)
        if variant not in BUMBLE_VARIANTS and variant not in extra_variants:
            problems.append(
                f"Bumble's Intel driver does not accept hardware variant "
                f"0x{variant:02X} (it knows 0x17, 0x19, 0x1C). The firmware file "
                "is chosen from CNVI/CNVR, not from the variant, so if the file "
                f"name looks right you can retry with --allow-variant 0x{variant:02X}."
            )
    if info.get(intel.ValueType.SECURE_BOOT_ENGINE_TYPE) is None:
        problems.append("The card did not report its secure boot engine type.")

    base = firmware_base_name(info)
    if base is None:
        problems.append("The card did not report CNVI/CNVR, firmware name unknown.")
    elif not (firmware_dir / f"{base}.sfi").is_file():
        problems.append(
            f"{base}.sfi is not in {firmware_dir}. Run "
            f"`leaudio-fetch-firmware --only {base}` (or without --only for all)."
        )
    return problems


class _PassThroughSplitter:
    """Stands in for Bumble's AclPacketSplitter: every bulk transfer is one packet."""

    def __init__(self, source: Any) -> None:
        self.source = source

    def feed(self, data: bytes) -> None:
        self.source.queue_packet(hci.HCI_ACL_DATA_PACKET, bytes(data))


@contextlib.contextmanager
def bootloader_bulk_events(source: Any) -> Iterator[None]:
    """Deliver bulk-endpoint data unchanged while the card is in its bootloader.

    Does nothing for sources that are not Bumble's UsbPacketSource (for
    example in tests).
    """
    splitters = getattr(source, "splitters", None)
    lock = getattr(source, "lock", None)
    if not isinstance(splitters, dict) or hci.HCI_ACL_DATA_PACKET not in splitters:
        yield
        return

    original_splitter = splitters[hci.HCI_ACL_DATA_PACKET]
    original_interval = getattr(source, "intr_interval", 0.0)
    with lock or contextlib.nullcontext():
        splitters[hci.HCI_ACL_DATA_PACKET] = _PassThroughSplitter(source)
        source.intr_interval = 0.0
    logger.debug("bulk endpoint: pass-through on, poll-sync off")
    try:
        yield
    finally:
        with lock or contextlib.nullcontext():
            if hasattr(original_splitter, "packet"):
                original_splitter.packet = b""  # drop any partial state
            splitters[hci.HCI_ACL_DATA_PACKET] = original_splitter
            source.intr_interval = original_interval
        logger.debug("bulk endpoint: splitter and poll-sync restored")


class ReportingIntelDriver(intel.Driver):
    """Bumble's Intel driver with three changes:

    - keeps the raw version info (`raw_info`) for reports,
    - can let more hardware variants through Bumble's variant check,
    - applies the bulk-endpoint workaround while loading, when given the
      transport source.

    Use it as the driver factory for `Host.reset`, e.g.
    `host.reset(driver_factory=lambda h: make_driver(h, source))`.
    """

    def __init__(
        self,
        host: Host,
        extra_variants: set[int] | None = None,
        source: Any | None = None,
    ) -> None:
        super().__init__(host)
        self.extra_variants = set(extra_variants or ())
        self.source = source
        self.raw_info: dict[intel.ValueType, Any] = {}

    async def read_device_info(self) -> dict[intel.ValueType, Any]:
        info = await super().read_device_info()
        self.raw_info = dict(info)
        logger.info("Intel card: %s", summary(info))
        hardware = info.get(intel.ValueType.HARDWARE_INFO)
        if (
            hardware is not None
            and int(hardware.variant) in self.extra_variants
            and hardware.variant not in BUMBLE_VARIANTS
        ):
            # Only the variant check in load_firmware looks at this value.
            info[intel.ValueType.HARDWARE_INFO] = intel.HardwareInfo(
                hardware.platform, intel.HardwareVariant.GARFIELD_PEAK
            )
        return info

    async def load_firmware(self) -> None:
        with bootloader_bulk_events(self.source):
            await super().load_firmware()


async def make_driver(
    host: Host, source: Any, extra_variants: set[int] | None = None
) -> ReportingIntelDriver:
    """Driver factory for `Host.reset(driver_factory=...)`."""
    return ReportingIntelDriver(host, extra_variants, source)


async def reboot_to_bootloader(host: Host) -> None:
    """Restart the card into its bootloader (RAM only), like
    `bumble-intel-util bootloader`. The next `Host.reset` with `make_driver`
    then loads our firmware instead of keeping the one that is running, e.g.
    Intel's Windows firmware after a stint in Windows Bluetooth mode."""
    host.send_hci_packet(
        intel.HCI_Intel_Reset_Command(
            reset_type=0x01, patch_enable=0x01, ddc_reload=0x01, boot_option=0x00, boot_address=0
        )
    )
    await asyncio.sleep(0.5)
