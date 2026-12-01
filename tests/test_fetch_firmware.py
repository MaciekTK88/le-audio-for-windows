from leaudio.fetch_firmware import parse_whence, resolve_wanted

WHENCE_SAMPLE = """
Driver: btusb - Bluetooth USB driver

File: intel/ibt-19-0-4.sfi
File: intel/ibt-0040-0041.sfi
File: intel/ibt-0040-0041.ddc
Link: intel/ibt-0040-4150.sfi -> ibt-0040-0041.sfi
Link: intel/ibt-0040-4150.ddc -> ibt-0040-0041.ddc
File: "intel/ibt-0040-1020.sfi"
File: intel/ibt-0190-0041-usb.sfi
File: intel/ibt-1190-0041-iml.sfi
Link: intel/ibt-0040-9999.sfi -> ../elsewhere/file.sfi
Version: BT_Solar_REL82251_23.50.26393.82251
"""


def test_parse_whence_keeps_only_tlv_names():
    entries = parse_whence(WHENCE_SAMPLE)
    assert entries.files == [
        "ibt-0040-0041.sfi",
        "ibt-0040-0041.ddc",
        "ibt-0040-1020.sfi",
    ]
    assert entries.links == {
        "ibt-0040-4150.sfi": "ibt-0040-0041.sfi",
        "ibt-0040-4150.ddc": "ibt-0040-0041.ddc",
    }


def test_resolve_all():
    files, links = resolve_wanted(parse_whence(WHENCE_SAMPLE), None)
    assert files == ["ibt-0040-0041.sfi", "ibt-0040-0041.ddc", "ibt-0040-1020.sfi"]
    assert set(links) == {"ibt-0040-4150.sfi", "ibt-0040-4150.ddc"}


def test_resolve_only_link_pulls_target():
    files, links = resolve_wanted(parse_whence(WHENCE_SAMPLE), ["ibt-0040-4150"])
    assert sorted(files) == ["ibt-0040-0041.ddc", "ibt-0040-0041.sfi"]
    assert links == {
        "ibt-0040-4150.ddc": "ibt-0040-0041.ddc",
        "ibt-0040-4150.sfi": "ibt-0040-0041.sfi",
    }


def test_resolve_only_unknown_is_empty():
    files, links = resolve_wanted(parse_whence(WHENCE_SAMPLE), ["ibt-dead-beef"])
    assert files == [] and links == {}
