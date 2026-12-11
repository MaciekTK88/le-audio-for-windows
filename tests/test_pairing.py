import asyncio
import json

import pytest
from bumble.testing.test_utils import TwoDevices

from leaudio import earbuds_info, headphones, pairing
from test_earbuds_info import fake_earbud_services


def test_saved_headphones_migrate_add_and_remove(tmp_path):
    (tmp_path / "earbuds.json").write_text(json.dumps(
        {"sirk": "ab" * 16, "members": ["AA:AA:AA:AA:AA:02/P", "AA:AA:AA:AA:AA:01/P"]}), encoding="utf-8")
    saved = headphones.load(tmp_path)  # the stage 2 set becomes the first entry
    assert [h.name for h in saved] == ["Earbuds"] and saved[0].kind == "earbuds"
    headphones.save(tmp_path, saved)
    headphones.add(tmp_path, headphones.Headphones("Headset", ["11:22:33:44:55:66/P"]))
    # Pairing the same earbuds again replaces the old entry instead of adding one.
    items = headphones.add(tmp_path, headphones.Headphones("EAH-AZ100", ["AA:AA:AA:AA:AA:02/P", "AA:AA:AA:AA:AA:01/P"]))
    assert [h.name for h in items] == ["Headset", "EAH-AZ100"]
    legacy = json.loads((tmp_path / "earbuds.json").read_text(encoding="utf-8"))
    assert legacy["members"] == items[-1].members  # the command-line tools use the newest
    assert headphones.remove(tmp_path, ["11:22:33:44:55:66/P"]).kind == "headset"
    assert [h.name for h in headphones.load(tmp_path)] == ["EAH-AZ100"]
    headphones.remove(tmp_path, ["AA:AA:AA:AA:AA:01/P", "AA:AA:AA:AA:AA:02/P"])  # any order
    assert headphones.load(tmp_path) == [] and not (tmp_path / "earbuds.json").exists()


def lc3_record(rates, durations, low, high):
    return {"codec": "LC3", "codec_id": 6, "capabilities": {
        "sampling_frequencies_hz": rates, "frame_durations_us": durations,
        "octets_per_frame": {"min": low, "max": high}, "channel_counts": [1]}}


def test_only_lc3_sinks_count_as_headphones():
    lc3 = {"ascs": {"sink_ases": [1]}, "pacs": {"sink_pac": [lc3_record([48000], [7500, 10000], 75, 155)]}}
    assert pairing.usable_sink(lc3)
    assert not pairing.usable_sink({**lc3, "ascs": {"present": False}})
    assert not pairing.usable_sink({**lc3, "pacs": {"sink_pac": [{"codec": "0xff"}]}})
    assert not pairing.usable_sink({"pacs": {}})
    # Only BAP's mandatory 24_2 (Issue 3 asked for headphones other than the AZ100): usable.
    assert pairing.usable_sink({**lc3, "pacs": {"sink_pac": [lc3_record([24000], [10000], 60, 60)]}})
    # LC3, but no BAP setting fits (octets outside every setting): refused, with the reason.
    odd = {**lc3, "pacs": {"sink_pac": [lc3_record([48000], [10000], 20, 30)]}}
    assert not pairing.usable_sink(odd) and pairing.lc3_sink_records(odd)
    assert "48 kHz, 10 ms, 20-30 B, 1 ch" in pairing.describe_sink(odd)


async def test_pairing_flow_against_a_virtual_earbud(monkeypatch):
    devices = TwoDevices()
    fake_earbud_services(devices[1])  # one earbud of a set of 2
    await devices.setup_connection()
    devices[0].pairing_config_factory = earbuds_info.just_works_pairing
    connection = devices.connections[0]

    async def connect_and_secure(_device, _candidate, _entry):
        await asyncio.wait_for(connection.pair(), 10)
        return connection, "paired"

    async def nothing_else_around(_device, _seconds, stop_when=None):
        return {}

    monkeypatch.setattr(earbuds_info, "connect_and_secure", connect_and_secure)
    monkeypatch.setattr(earbuds_info, "scan", nothing_else_around)
    states = []
    flow = pairing.Pairing(devices[0], on_change=lambda s: states.append(s.phase))
    flow.candidates["virtual"] = earbuds_info.Candidate(
        connection.peer_address, {"name": "Virtual Buds"}, connectable=True)
    result = await asyncio.wait_for(flow.pair("virtual"), 30)
    assert result.name == "Virtual Buds" and result.sirk  # SIRK read over the encrypted link
    assert result.members == [str(connection.peer_address)]  # the other earbud never showed up
    assert states[0] == "pairing" and flow.state.phase == "done"


def test_forget_picks_the_entry_by_its_members_not_its_name(tmp_path):
    first = headphones.Headphones("EAH-AZ100", ["AA:AA:AA:AA:AA:01/P", "AA:AA:AA:AA:AA:02/P"])
    second = headphones.Headphones("EAH-AZ100", ["AA:AA:AA:AA:AA:03/P", "AA:AA:AA:AA:AA:04/P"])
    headphones.add(tmp_path, first)
    headphones.add(tmp_path, second)
    assert headphones.remove(tmp_path, second.members).members == second.members
    assert [h.members for h in headphones.load(tmp_path)] == [first.members]


def test_state_files_are_replaced_whole(tmp_path, monkeypatch):
    import os

    from leaudio import paths, service

    headphones.add(tmp_path, headphones.Headphones("Headset", ["AA:AA:AA:AA:AA:05/P"]))
    service.Config(device="Speakers").save(tmp_path)

    def crash(src, dst):  # power lost before the new file took the old one's place
        raise OSError("crash")

    monkeypatch.setattr(paths.os, "replace", crash)
    for broken_save in (lambda: headphones.add(tmp_path, headphones.Headphones("New", ["AA:AA:AA:AA:AA:06/P"])),
                        lambda: service.Config(device="Other").save(tmp_path)):
        try:
            broken_save()
        except OSError:
            pass
    monkeypatch.setattr(paths.os, "replace", os.replace)
    assert [h.name for h in headphones.load(tmp_path)] == ["Headset"]  # the old file, whole
    assert service.Config.load(tmp_path).device == "Speakers"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["earbuds.json", "headphones.json", "service.json"]
    (tmp_path / "service.json").write_text("[]", encoding="utf-8")  # valid JSON, wrong shape
    assert service.Config.load(tmp_path) == service.Config()


async def test_a_link_that_drops_while_pairing_fails_the_pairing_not_the_card():
    """Bumble cancels the GATT requests of a link that drops. That
    CancelledError used to leave Pairing.pair and Service._run_pairing (both
    caught Exception only) and restarted the card; the window hung."""
    flow = pairing.Pairing(device=None)
    flow.candidates["buds"] = earbuds_info.Candidate("AA:AA:AA:AA:AA:01", {"name": "Buds"}, connectable=True)

    async def link_dropped(_candidate, _connections):
        request = asyncio.get_running_loop().create_future()  # a GATT read Bumble cancels
        asyncio.get_running_loop().call_soon(request.cancel)
        await request

    flow._pair_one = link_dropped
    with pytest.raises(pairing.PairingLinkLost):
        await asyncio.wait_for(flow.pair("buds"), 5)
    assert flow.state.phase == "failed" and "disconnected" in flow.state.message


async def test_quitting_while_pairing_still_cancels():
    flow = pairing.Pairing(device=None)
    flow.candidates["buds"] = earbuds_info.Candidate("AA:AA:AA:AA:AA:01", {"name": "Buds"}, connectable=True)

    async def slow(_candidate, _connections):
        await asyncio.sleep(60)

    flow._pair_one = slow
    task = asyncio.ensure_future(flow.pair("buds"))
    await asyncio.sleep(0.05)
    task.cancel()  # our own task (quit): not converted into a pairing failure
    with pytest.raises(asyncio.CancelledError):
        await task
