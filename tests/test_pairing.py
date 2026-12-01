import asyncio
import json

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
    assert headphones.remove(tmp_path, "Headset").kind == "headset"
    assert [h.name for h in headphones.load(tmp_path)] == ["EAH-AZ100"]
    headphones.remove(tmp_path, "EAH-AZ100")
    assert headphones.load(tmp_path) == [] and not (tmp_path / "earbuds.json").exists()


def test_only_lc3_sinks_count_as_headphones():
    lc3 = {"ascs": {"sink_ases": [1]}, "pacs": {"sink_pac": [{"codec": "LC3", "codec_id": 6}]}}
    assert pairing.usable_sink(lc3)
    assert not pairing.usable_sink({**lc3, "ascs": {"present": False}})
    assert not pairing.usable_sink({**lc3, "pacs": {"sink_pac": [{"codec": "0xff"}]}})
    assert not pairing.usable_sink({"pacs": {}})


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
