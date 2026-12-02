import threading

from bumble import hci
from bumble.transport.usb import AclPacketSplitter

from leaudio.intel_card import bootloader_bulk_events

# HCI Command Complete for Intel Secure Send (opcode 0xFC09), status 0, as the
# bootloader sends it on the bulk endpoint.
SECURE_SEND_COMPLETE = bytes.fromhex("0e040109fc00")


def test_bumble_acl_splitter_swallows_bootloader_event():
    """Documents the Bumble bug the workaround is for."""
    emitted = []
    splitter = AclPacketSplitter(emitted.append)
    splitter.feed(SECURE_SEND_COMPLETE)
    assert emitted == []  # waits for a 0x0901-byte "ACL packet"


class FakeUsbSource:
    def __init__(self):
        self.queued = []
        self.lock = threading.Lock()
        self.intr_interval = 0.004
        self.splitters = {
            hci.HCI_ACL_DATA_PACKET: AclPacketSplitter(
                lambda packet: self.queue_packet(hci.HCI_ACL_DATA_PACKET, packet)
            )
        }

    def queue_packet(self, packet_type, packet):
        self.queued.append((packet_type, packet))


def test_pass_through_delivers_event_and_restores():
    source = FakeUsbSource()
    original = source.splitters[hci.HCI_ACL_DATA_PACKET]
    with bootloader_bulk_events(source):
        assert source.intr_interval == 0.0
        source.splitters[hci.HCI_ACL_DATA_PACKET].feed(SECURE_SEND_COMPLETE)
        source.splitters[hci.HCI_ACL_DATA_PACKET].feed(SECURE_SEND_COMPLETE)
    assert source.queued == [(hci.HCI_ACL_DATA_PACKET, SECURE_SEND_COMPLETE)] * 2
    assert source.splitters[hci.HCI_ACL_DATA_PACKET] is original
    assert source.intr_interval == 0.004

    # After loading, normal ACL reassembly works again.
    acl = bytes.fromhex("0100030061626364")[:7]  # handle 1, length 3, "abc"
    source.splitters[hci.HCI_ACL_DATA_PACKET].feed(acl)
    assert source.queued[-1] == (hci.HCI_ACL_DATA_PACKET, acl)


def test_pass_through_ignores_non_usb_sources():
    with bootloader_bulk_events(object()):
        pass
    with bootloader_bulk_events(None):
        pass


def test_summary_names_variant_and_firmware():
    from bumble.drivers import intel

    from leaudio.intel_card import summary

    # What our AX211 reports in its bootloader (docs/FINDINGS.md, 2026-11-30).
    info = {
        intel.ValueType.CURRENT_MODE_OF_OPERATION: intel.ModeOfOperation.BOOTLOADER,
        intel.ValueType.HARDWARE_INFO: intel.HardwareInfo(intel.HardwarePlatform.INTEL_37,
                                                          intel.HardwareVariant.GARFIELD_PEAK),
        intel.ValueType.CNVI: 0x1040,
        intel.ValueType.CNVR: 0x0041,
        intel.ValueType.SECURE_BOOT_ENGINE_TYPE: intel.SecureBootEngineType.ECDSA,
    }
    assert summary(info) == ("mode BOOTLOADER, platform 0x37, variant 0x19, firmware ibt-1040-0041, "
                             "secure boot ECDSA")
    assert summary({}) == "mode None, firmware unknown (no CNVI/CNVR)"
