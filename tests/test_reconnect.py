"""Reconnecting to saved headphones without the card: bounded waits, lost
bonds, links that drop, and pairing while the sound output is missing."""

import asyncio
import types

import pytest
from bumble import core, hci

from leaudio import headphones, link, service

LEFT, RIGHT = "AA:AA:AA:AA:AA:01/P", "AA:AA:AA:AA:AA:02/P"


class FakeConnection:
    EVENT_DISCONNECTION = "disconnection"

    def __init__(self, handle=1, encrypt=None):
        self.handle = handle
        self.listeners = {}
        self.disconnected = False
        self._encrypt = encrypt

    def on(self, event, handler):
        self.listeners.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        self.listeners[event].remove(handler)

    def emit(self, event, *args):
        for handler in list(self.listeners.get(event, [])):
            handler(*args)

    async def encrypt(self):
        if self._encrypt is not None:
            await self._encrypt(self)

    async def disconnect(self):
        self.disconnected = True


class FakeKeystore:
    def __init__(self, bonded):
        self.bonded = set(bonded)

    async def get(self, name):
        return object() if name in self.bonded else None


class FakeDevice:
    """Bumble's Device as connect_bounded sees it."""

    def __init__(self, connect, bonded=(LEFT, RIGHT)):
        self._connect = connect
        self.keystore = FakeKeystore(bonded)
        self.is_scanning = False
        self.is_le_connecting = False
        self.connections = {}

    async def connect(self, address, timeout):
        return await self._connect(self, address, timeout)


async def test_a_resolution_scan_that_finds_nothing_is_given_up():
    async def scan_forever(device, address, timeout):  # Bumble's find_peer_by_identity_address
        device.is_scanning = True
        try:
            await asyncio.Event().wait()
        finally:
            device.is_scanning = False

    device = FakeDevice(scan_forever)
    with pytest.raises(core.TimeoutError):
        await asyncio.wait_for(link.connect_bounded(device, hci.Address("AA:AA:AA:AA:AA:01"), 0.3), 5)
    assert not device.is_scanning


async def test_a_create_connection_is_left_to_bumbles_own_timeout():
    async def slow_connect(device, address, timeout):
        device.is_le_connecting = True  # LE Create Connection sent: not safe to cancel
        await asyncio.sleep(0.5)
        device.is_le_connecting = False
        return "connection"

    device = FakeDevice(slow_connect)
    assert await link.connect_bounded(device, hci.Address("AA:AA:AA:AA:AA:01"), 0.1) == "connection"


async def connect_with(encrypt, bonded=(LEFT, RIGHT)):
    connection = FakeConnection(encrypt=encrypt)

    async def connect(device, address, timeout):
        return connection

    return await link.connect_member(FakeDevice(connect, bonded), LEFT, timeout=1), connection


async def test_refused_keys_and_missing_bonds_are_lost_bonds():
    async def refuse(connection):
        raise hci.HCI_Error(hci.HCI_PIN_OR_KEY_MISSING_ERROR)

    with pytest.raises(link.LostBond) as error:
        await connect_with(refuse)
    assert error.value.member == LEFT and "pair it again" in str(error.value)
    with pytest.raises(link.LostBond):
        await connect_with(None, bonded=())

    async def other(connection):
        raise hci.HCI_Error(hci.HCI_CONNECTION_TIMEOUT_ERROR)

    with pytest.raises(hci.HCI_Error):  # not a lost bond: tried again later
        await connect_with(other)


async def test_a_link_that_drops_while_encrypting_is_not_a_card_error():
    async def drop(connection):  # what Bumble's cancel_on_disconnection does
        connection.emit(connection.EVENT_DISCONNECTION, hci.HCI_REMOTE_USER_TERMINATED_CONNECTION_ERROR)
        raise asyncio.CancelledError("abort: disconnection event occurred.")

    with pytest.raises(link.PeerLeft):
        await connect_with(drop)

    async def drop_refusing(connection):
        connection.emit(connection.EVENT_DISCONNECTION, hci.HCI_AUTHENTICATION_FAILURE_ERROR)
        raise asyncio.CancelledError("abort: disconnection event occurred.")

    with pytest.raises(link.LostBond):
        await connect_with(drop_refusing)


def new_service(tmp_path):
    svc = service.Service(service.Config(), state_dir=tmp_path)
    svc._stop = asyncio.Event()
    svc._wake = asyncio.Event()
    svc._loop = asyncio.get_running_loop()
    return svc


async def test_an_earbud_that_lost_our_bond_is_skipped(monkeypatch, tmp_path):
    attempts = []
    device = types.SimpleNamespace(connections={})

    async def connect_member(_device, member, timeout, interrupt=None):
        attempts.append(member)
        if member == RIGHT:
            raise link.LostBond(member, "PIN or key missing")
        device.connections[1] = FakeConnection(1)
        return device.connections[1]

    monkeypatch.setattr(link, "connect_member", connect_member)
    svc = new_service(tmp_path)
    buds = headphones.Headphones("Buds", [RIGHT, LEFT])
    connections = await asyncio.wait_for(svc._wait_for_earbuds(device, [buds]), 5)
    assert [c.handle for c in connections] == [1]  # the left one, without waiting for the right
    assert svc._is_refused(RIGHT) and not svc._is_refused(LEFT)
    attempts.clear()
    await asyncio.wait_for(svc._wait_for_earbuds(device, [buds]), 5)
    assert attempts == [LEFT]  # the refused one is not asked again for a while

    svc._refused[LEFT] = svc._refused[RIGHT]
    assert await asyncio.wait_for(svc._wait_for_earbuds(device, [buds]), 5) == []


async def test_other_refusals_are_tried_again(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "SECOND_EARBUD_S", 0.05)
    attempts = []
    device = types.SimpleNamespace(connections={})

    async def connect_member(_device, member, timeout, interrupt=None):
        attempts.append(member)
        await asyncio.sleep(0.01)
        if len(attempts) < 3:
            raise hci.HCI_Error(hci.HCI_CONNECTION_FAILED_TO_BE_ESTABLISHED_ERROR)
        if len(attempts) < 4:
            raise link.PeerLeft("back in the case")
        device.connections[1] = FakeConnection(1)
        return device.connections[1]

    monkeypatch.setattr(link, "connect_member", connect_member)
    svc = new_service(tmp_path)
    connections = await asyncio.wait_for(svc._wait_for_earbuds(device, [headphones.Headphones("Set", [LEFT])]), 5)
    assert len(connections) == 1 and attempts == [LEFT] * 4


async def test_pairing_starts_while_the_sound_output_is_missing(monkeypatch, tmp_path):
    headphones.add(tmp_path, headphones.Headphones("Buds", [LEFT, RIGHT]))
    monkeypatch.setattr(service.audio_output, "find_output", lambda name: None)
    svc = new_service(tmp_path)
    paired = []

    async def run_pairing(device):
        paired.append(device)
        svc._pairing_wanted = False
        svc._stop.set()

    async def no_earbuds(device, saved):
        raise AssertionError("no output: must not connect")

    monkeypatch.setattr(svc, "_run_pairing", run_pairing)
    monkeypatch.setattr(svc, "_wait_for_earbuds", no_earbuds)
    asyncio.get_running_loop().call_later(0.1, svc._do_start_pairing)
    await asyncio.wait_for(svc._serve_card(None, "card", None), 5)
    assert paired == ["card"]
    assert svc.status.state == "setup" and "No playback device" in svc.status.text


async def test_all_headphones_refused_says_pair_again(monkeypatch, tmp_path):
    headphones.add(tmp_path, headphones.Headphones("Buds", [LEFT, RIGHT]))
    svc = new_service(tmp_path)
    svc._refused = {LEFT: float("inf"), RIGHT: float("inf")}
    asyncio.get_running_loop().call_later(0.1, svc.request_stop)
    await asyncio.wait_for(svc._serve_card(None, None, None), 5)
    assert svc.status.state == "setup" and "Pair Buds again" in svc.status.text


async def test_a_request_from_the_tray_stops_the_resolution_scan_at_once():
    async def scan_forever(device, address, timeout):
        device.is_scanning = True
        try:
            await asyncio.Event().wait()
        finally:
            device.is_scanning = False

    interrupt = asyncio.Event()
    asyncio.get_running_loop().call_later(0.2, interrupt.set)
    started = asyncio.get_running_loop().time()
    with pytest.raises(core.TimeoutError):
        await link.connect_bounded(FakeDevice(scan_forever), hci.Address("AA:AA:AA:AA:AA:01"), 60, interrupt)
    assert asyncio.get_running_loop().time() - started < 2


async def test_waiting_for_headphones_in_their_case_lets_requests_through(monkeypatch, tmp_path):
    """Seen 2026-12-01: earbuds in the case, tray "Waiting for ...", and Card
    mode did nothing. Mode, pairing, Bluetooth off and quit go through now."""
    monkeypatch.setattr(service, "CONNECT_TRY_S", 60.0)

    async def connect_member(_device, member, timeout, interrupt=None):  # Bumble scanning, nobody there
        if interrupt is None:
            await asyncio.sleep(timeout)
        else:
            await asyncio.wait_for(interrupt.wait(), timeout)
        raise core.TimeoutError()

    monkeypatch.setattr(link, "connect_member", connect_member)
    buds = [headphones.Headphones("Buds", [LEFT, RIGHT])]
    device = types.SimpleNamespace(connections={})
    requests = [lambda svc: svc._do_mode("windows"), lambda svc: svc._do_start_pairing(),
                lambda svc: svc._do_bluetooth(False), lambda svc: svc._do_stop()]
    for request in requests:
        svc = new_service(tmp_path)
        svc._wake.set()  # left over from before: must not end the wait by itself
        waiting = asyncio.ensure_future(svc._wait_for_earbuds(device, buds))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        request(svc)
        assert await asyncio.wait_for(waiting, 2) == []
