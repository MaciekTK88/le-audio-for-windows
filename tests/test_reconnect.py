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

    with pytest.raises(link.PeerLeft) as dropped:
        await connect_with(other)
    assert dropped.value.reason == hci.HCI_CONNECTION_TIMEOUT_ERROR


async def test_release_during_encryption_frees_the_link_promptly():
    interrupt = asyncio.Event()

    async def encrypt(connection):
        interrupt.set()
        await asyncio.Event().wait()

    connection = FakeConnection(encrypt=encrypt)

    async def connect(device, address, timeout):
        return connection

    with pytest.raises(link.SetupAborted):
        await asyncio.wait_for(link.connect_member(FakeDevice(connect), LEFT, interrupt=interrupt), 2)
    assert connection.disconnected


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
    saved = [headphones.Headphones("Set", [LEFT])]
    # A connection dropped while encrypting can already trigger a spoken
    # "connected". End this round and let the service apply its hold.
    assert await asyncio.wait_for(svc._wait_for_earbuds(device, saved), 5) == []
    assert attempts == [LEFT] * 3 and svc._short_links == 1
    connections = await asyncio.wait_for(svc._wait_for_earbuds(device, saved), 5)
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
    await asyncio.wait_for(svc._serve_card(None, "card"), 5)
    assert paired == ["card"]
    assert svc.status.state == "setup" and "No playback device" in svc.status.text


async def test_all_headphones_refused_says_pair_again(monkeypatch, tmp_path):
    headphones.add(tmp_path, headphones.Headphones("Buds", [LEFT, RIGHT]))
    svc = new_service(tmp_path)
    svc._refused = {LEFT: float("inf"), RIGHT: float("inf")}
    asyncio.get_running_loop().call_later(0.1, svc.request_stop)
    await asyncio.wait_for(svc._serve_card(None, None), 5)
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


async def test_a_new_audio_mode_applies_whole_to_the_next_stream(monkeypatch, tmp_path):
    """Seen in the 2026-12-06 review: the card session's link options were
    reused, so after Low latency -> Most stable the next stream kept 48_5 and
    RTN 2 / 8 ms and took only depth and buffer from the new mode."""
    headphones.add(tmp_path, headphones.Headphones("Buds", [LEFT]))
    svc = new_service(tmp_path)
    monkeypatch.setattr(svc, "_playback_problem", lambda: None)
    streams = []

    async def one_earbud(device, saved):
        return [FakeConnection(1)]

    async def stream(transport, device, connections, options):
        streams.append((options.setting.name, options.retransmission_number, options.max_transport_latency_ms))
        if len(streams) == 1:
            svc._session_stop = asyncio.Event()
            svc._do_audio_mode("stable")  # picked in the tray menu while streaming
        else:
            svc._stop.set()

    async def gone(connection):
        pass

    monkeypatch.setattr(svc, "_wait_for_earbuds", one_earbud)
    monkeypatch.setattr(svc, "_stream", stream)
    monkeypatch.setattr(link, "disconnect_quietly", gone)
    await asyncio.wait_for(svc._serve_card(None, None), 5)
    stable = service.AUDIO_MODES["stable"]
    assert streams == [("48_5", 2, 8),
                       (stable.setting, stable.retransmission_number, stable.max_transport_latency_ms)]


async def test_a_card_mode_or_bluetooth_request_ends_pairing(monkeypatch, tmp_path):
    """Before, only Quit and the pairing window's own commands ended the
    pairing loop: Card mode and Bluetooth off waited for the window to close."""
    from leaudio import pairing

    class NoScan:
        def __init__(self, device, on_change=None):
            self.state = pairing.PairingState(phase="scanning")

        async def scan(self, until):
            await until.wait()

    monkeypatch.setattr(service.pairing, "Pairing", NoScan)
    for request in (lambda svc: svc._do_mode("windows"), lambda svc: svc._do_bluetooth(False)):
        svc = new_service(tmp_path)
        svc._do_start_pairing()
        pairing_task = asyncio.ensure_future(svc._run_pairing(device=None))
        await asyncio.sleep(0.2)
        assert not pairing_task.done()
        request(svc)
        await asyncio.wait_for(pairing_task, 2)
        assert svc.pairing_state is None and not svc._pairing_wanted


async def test_reconnect_ends_a_setup_pause_at_once(tmp_path):
    """The setup guide asks for this after the firmware download: load the
    card now, not after the 15 s retry pause."""
    svc = new_service(tmp_path)
    pause = asyncio.ensure_future(svc._pause(15))
    await asyncio.sleep(0.05)
    svc.request_reconnect()  # from another thread in the app; here the loop's own
    await asyncio.wait_for(pause, 2)


class FakeCapture:
    def __init__(self, device, rate):
        pass

    def start(self, ring):
        raise AssertionError("the stream must not start")

    def stop(self):
        pass


def setup_dropped_by(reason):
    """link.streaming for an earbud that ends its link at our first GATT
    request: Bumble then cancels that request (seen 2026-12-10, reason 0x14)."""
    import contextlib

    @contextlib.asynccontextmanager
    async def streaming(device, connections, options, report=None, transport=None, abort=None):
        connections[0].emit(FakeConnection.EVENT_DISCONNECTION, reason)
        request = asyncio.get_running_loop().create_future()
        request.cancel()  # gatt_client.on_disconnection
        await request
        yield None

    return streaming


async def test_an_earbud_that_ends_the_link_during_setup_is_a_refusal(monkeypatch, tmp_path):
    monkeypatch.setattr(service.capture, "LoopbackCapture", FakeCapture)
    svc = new_service(tmp_path)
    monkeypatch.setattr(svc, "_restore_output", lambda: "nothing to restore")
    connections = [FakeConnection(1), FakeConnection(2)]
    monkeypatch.setattr(link, "streaming", setup_dropped_by(LOW_RESOURCES))
    with pytest.raises(service.EarbudRefused) as refused:
        await asyncio.wait_for(svc._stream(None, None, connections, svc._options()), 5)
    assert refused.value.reasons == [0x14]
    # A link lost for another reason (out of range, the card) stays a stream
    # failure: three of those in a row restart the card.
    monkeypatch.setattr(link, "streaming", setup_dropped_by(hci.HCI_CONNECTION_TIMEOUT_ERROR))
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(svc._stream(None, None, connections, svc._options()), 5)


LOW_RESOURCES = hci.HCI_REMOTE_DEVICE_TERMINATED_CONNECTION_DUE_TO_LOW_RESOURCES_ERROR
POWER_OFF = hci.HCI_REMOTE_DEVICE_TERMINATED_CONNECTION_DUE_TO_POWER_OFF_ERROR


class PhoneInUse:
    """Earbuds that a phone uses: they accept our link and end it when the
    stream is set up. Counts our connections (each is a spoken "connected")."""

    def __init__(self, monkeypatch, tmp_path):
        self.rounds = 0
        self.sound = False
        buds = headphones.Headphones("Buds", [LEFT, RIGHT])
        headphones.add(tmp_path, buds)
        self.svc = svc = new_service(tmp_path)

        async def both_earbuds(device, saved):
            self.rounds += 1
            svc.current = buds
            return [FakeConnection(1), FakeConnection(2)]

        monkeypatch.setattr(service.capture, "LoopbackCapture", FakeCapture)
        monkeypatch.setattr(link, "streaming", setup_dropped_by(LOW_RESOURCES))
        monkeypatch.setattr(service, "RETRY_AFTER_S", (0.02, 0.02, 0.02, 0.02, 60.0))
        monkeypatch.setattr(service, "HOLD_POLL_S", 0.01)
        monkeypatch.setattr(service.audio_output, "find_output", lambda name: {"id": "cable", "name": name})
        monkeypatch.setattr(service.audio_output, "playing", lambda device_id=None: self.sound)
        monkeypatch.setattr(svc, "_restore_output", lambda: "nothing to restore")
        monkeypatch.setattr(svc, "_wait_for_earbuds", both_earbuds)


async def test_earbuds_in_use_by_a_phone_are_left_alone_while_the_pc_is_silent(monkeypatch, tmp_path):
    """2026-12-10: listening on the phone with the tray running, the earbuds
    said "connected" every 13-20 s for half an hour; the PC was silent."""
    phone = PhoneInUse(monkeypatch, tmp_path)
    svc = phone.svc
    card = asyncio.ensure_future(svc._serve_card(None, None))
    await asyncio.sleep(0.6)
    assert phone.rounds == 1
    assert svc.status.state == "waiting" and "Reconnect headphones" in svc.status.text
    svc.request_reconnect()  # one explicit attempt
    await asyncio.sleep(0.6)
    assert phone.rounds == 2
    phone.sound = True
    await asyncio.sleep(0.6)
    assert phone.rounds == 3 and svc._short_links == 2  # continuous sound cannot keep retrying
    phone.sound = False
    await asyncio.sleep(0.3)
    phone.sound = True
    await asyncio.sleep(0.3)
    assert phone.rounds == 4 and svc._short_links == 3
    assert not card.done()  # not the card's fault: no restart
    svc.request_stop()
    await asyncio.wait_for(card, 2)


async def test_release_for_phone_stops_a_stream_and_blocks_pc_sound_until_reconnect(monkeypatch, tmp_path):
    phone = PhoneInUse(monkeypatch, tmp_path)
    svc = phone.svc
    phone.sound = True
    monkeypatch.setattr(service.capture, "LoopbackCapture", StartingCapture)
    monkeypatch.setattr(link, "streaming", streaming_with(svc._options().setting))
    monkeypatch.setattr(service.audio_output, "effects_warning", lambda name: None)
    svc.config.auto_switch = False
    started = asyncio.Event()
    released = asyncio.Event()
    svc.on_status = lambda status: released.set() if "Released for phone" in status.text else None

    async def stream(session, reader, args, report, source, stop):
        started.set()
        await stop.wait()

    monkeypatch.setattr(service.play, "stream_live", stream)
    card = asyncio.create_task(svc._serve_card(None, None))
    await asyncio.wait_for(started.wait(), 2)
    svc.release_for_phone()
    await asyncio.wait_for(released.wait(), 2)
    started.clear()
    await asyncio.sleep(0.2)
    assert phone.rounds == 1 and not svc._streaming and not svc._listening()
    svc.request_reconnect()
    await asyncio.wait_for(started.wait(), 2)
    assert phone.rounds == 2 and svc._listening()
    svc.request_stop()
    await asyncio.wait_for(card, 2)


async def test_startup_cis_timeout_reopens_card_without_bypassing_hold(monkeypatch, tmp_path):
    phone = PhoneInUse(monkeypatch, tmp_path)
    svc = phone.svc
    monkeypatch.setattr(service.capture, "LoopbackCapture", StartingCapture)
    monkeypatch.setattr(link, "streaming", streaming_with(svc._options().setting))
    monkeypatch.setattr(service.audio_output, "effects_warning", lambda name: None)
    svc.config.auto_switch = False

    async def timeout(session, reader, args, report, source, stop):
        report["cis_lost"] = ["right"]
        report["cis_reasons"] = [hci.HCI_CONNECTION_TIMEOUT_ERROR]

    monkeypatch.setattr(service.play, "stream_live", timeout)
    await asyncio.wait_for(svc._serve_card(None, None), 2)
    assert svc._short_links == 1
    next_card = asyncio.create_task(svc._serve_card(None, None))
    await asyncio.sleep(0.2)
    assert not next_card.done() and phone.rounds == 1
    svc.request_reconnect()
    await asyncio.wait_for(next_card, 2)
    assert phone.rounds == 2


async def test_a_notification_sound_does_not_end_the_hold(monkeypatch, tmp_path):
    svc = PhoneInUse(monkeypatch, tmp_path).svc
    looks = []

    def playing(device_id=None):
        looks.append(device_id)
        return len(looks) % 10 in (1, 2)  # a short sound now and then

    monkeypatch.setattr(service.audio_output, "playing", playing)
    svc._short_links = 2
    hold = asyncio.ensure_future(svc._hold_off())
    await asyncio.sleep(0.6)
    assert not hold.done() and len(looks) > 10 and set(looks) == {"cable"}
    monkeypatch.setattr(service.audio_output, "playing", lambda device_id=None: True)
    await asyncio.wait_for(hold, 2)


async def test_which_links_count_as_short(tmp_path):
    svc = new_service(tmp_path)
    svc._count_link(5, [hci.HCI_CONNECTION_TIMEOUT_ERROR], lost=True)
    svc._count_link(0, [LOW_RESOURCES], lost=True)
    assert svc._short_links == 2
    svc._count_link(5, [], lost=False)  # ended by a request, e.g. another audio mode
    assert svc._short_links == 2
    svc._count_link(5, [POWER_OFF], lost=True)  # put into the case: a fresh start
    assert svc._short_links == 0
    svc._count_link(5, [], lost=True)
    svc._count_link(3600, [hci.HCI_CONNECTION_TIMEOUT_ERROR], lost=True)  # it worked; then out of range
    assert svc._short_links == 0
    svc._count_link(3600, [LOW_RESOURCES], lost=True)  # a phone can take over after a long stream
    assert svc._short_links == 1
    svc._count_link(3600, [POWER_OFF], lost=True)
    svc._stop.set()
    svc._count_link(5, [], lost=True)  # quitting
    assert svc._short_links == 0


async def test_links_that_end_before_the_stream_count_too(monkeypatch, tmp_path):
    """The usual case on 2026-12-10: one earbud connected and was gone again
    while we waited for the other one."""
    monkeypatch.setattr(service, "SECOND_EARBUD_S", 0.05)
    device = types.SimpleNamespace(connections={})
    buds = [headphones.Headphones("Buds", [LEFT, RIGHT])]

    async def connects_and_drops(_device, member, timeout, interrupt=None):
        await asyncio.sleep(0.01)
        if member == LEFT:
            return FakeConnection(1)  # not in device.connections any more
        raise core.TimeoutError()

    monkeypatch.setattr(link, "connect_member", connects_and_drops)
    svc = new_service(tmp_path)
    assert await asyncio.wait_for(svc._wait_for_earbuds(device, buds), 5) == []
    assert svc._short_links == 1

    async def drops_while_encrypting(_device, member, timeout, interrupt=None):
        await asyncio.sleep(0.01)
        raise link.PeerLeft(f"{member} disconnected while encrypting")

    monkeypatch.setattr(link, "connect_member", drops_while_encrypting)
    assert await asyncio.wait_for(svc._wait_for_earbuds(device, buds), 5) == []
    assert svc._short_links == 2


async def test_a_partial_handoff_releases_the_remaining_member(monkeypatch, tmp_path):
    svc = new_service(tmp_path)
    buds = [headphones.Headphones("Buds", [LEFT, RIGHT])]
    first, second = FakeConnection(1), FakeConnection(1)  # reused controller handle
    device = types.SimpleNamespace(connections={})

    async def connect(device, member, timeout, interrupt):
        if member == LEFT:
            device.connections[1] = first
            return first
        first.emit(first.EVENT_DISCONNECTION, LOW_RESOURCES)
        device.connections[1] = second
        return second

    monkeypatch.setattr(link, "connect_member", connect)
    assert await svc._wait_for_earbuds(device, buds) == []
    assert svc._short_links == 1 and second.disconnected and not first.disconnected


def test_the_hold_status_fits_the_tray_tooltip():
    for needs_restart in (False, True):
        text = service.hold_text("Technics EAH-AZ100", needs_restart)
        assert "phone" in text and len(f"LE Audio: {text}") <= 127  # tray.on_status


class StartingCapture(FakeCapture):
    rates = []

    def __init__(self, device, rate):
        StartingCapture.rates.append(rate)

    def start(self, ring):
        pass


def streaming_with(setting):
    """link.streaming for headphones that took `setting` (options.adapt)."""
    import contextlib

    @contextlib.asynccontextmanager
    async def streaming(device, connections, options, report=None, transport=None, abort=None):
        assert options.adapt  # the tray lets the headphones' PACS decide
        earbuds = [types.SimpleNamespace(side="left"), types.SimpleNamespace(side="right")]
        yield types.SimpleNamespace(earbuds=earbuds, parameters=types.SimpleNamespace(setting=setting))

    return streaming


async def test_the_tray_reads_frames_for_the_setting_the_headphones_took(monkeypatch, tmp_path):
    """Issue 3: Windows audio is captured at 48 kHz whatever the headphones
    take; the frames follow the session's frame duration (24_2: 10 ms)."""
    from leaudio import le_audio, play

    setting = {s.name: s for s in le_audio.BAP_LC3_SETTINGS}["24_2"]
    monkeypatch.setattr(service.capture, "LoopbackCapture", StartingCapture)
    monkeypatch.setattr(link, "streaming", streaming_with(setting))
    frames = []

    async def stream_live(session, reader, args, report, source, stop=None):
        frames.append(reader.frame)

    monkeypatch.setattr(play, "stream_live", stream_live)
    svc = new_service(tmp_path)
    svc.config.auto_switch = False
    monkeypatch.setattr(service.audio_output, "effects_warning", lambda name: None)
    monkeypatch.setattr(svc, "_restore_output", lambda: "nothing to restore")
    await asyncio.wait_for(svc._stream(None, None, [FakeConnection(1), FakeConnection(2)], svc._options()), 5)
    assert StartingCapture.rates[-1] == 48000 and frames == [480]


async def test_headphones_that_take_nothing_we_send_do_not_restart_the_card(monkeypatch, tmp_path):
    import contextlib

    @contextlib.asynccontextmanager
    async def streaming(device, connections, options, report=None, transport=None, abort=None):
        raise link.Unsupported("these headphones take no LC3 setting this app can send (LC3 48 kHz, 10 ms, 20-30 B, 1 ch)")
        yield None

    buds = headphones.Headphones("Buds", [LEFT, RIGHT])
    headphones.add(tmp_path, buds)
    svc = new_service(tmp_path)
    rounds = []

    async def both_earbuds(device, saved):
        rounds.append(1)
        svc.current = buds
        return [FakeConnection(1), FakeConnection(2)]

    monkeypatch.setattr(service.capture, "LoopbackCapture", FakeCapture)
    monkeypatch.setattr(link, "streaming", streaming)
    monkeypatch.setattr(service.audio_output, "find_output", lambda name: {"id": "cable", "name": name})
    monkeypatch.setattr(svc, "_restore_output", lambda: "nothing to restore")
    monkeypatch.setattr(svc, "_wait_for_earbuds", both_earbuds)
    card = asyncio.ensure_future(svc._serve_card(None, None))
    await asyncio.sleep(0.3)
    assert len(rounds) == 1  # a long pause: every try is a "connected" in the user's ears
    assert svc.status.state == "setup" and svc.status.text.startswith("Buds: these headphones take no LC3")
    assert not card.done()
    svc.request_stop()
    await asyncio.wait_for(card, 2)


async def test_setup_stops_when_an_earbud_leaves_or_the_tray_asks():
    """2026-12-10: stream setup waited 30 s and more on GATT timeouts for an
    earbud that had already left (Bumble: "connection 0x0801 not found"), and
    Quit exited after its 20 s wait with both links still open on the card."""
    cleaned = []

    async def hanging_setup():
        try:
            await asyncio.Event().wait()  # a GATT request nobody answers
        finally:
            cleaned.append(True)  # open_session releases what it configured

    abort = asyncio.Event()
    asyncio.get_running_loop().call_later(0.05, abort.set)
    with pytest.raises(link.SetupAborted):
        await asyncio.wait_for(link.unless_aborted(abort, hanging_setup()), 2)
    assert cleaned == [True]
    # Already set: the setup does not start at all.
    with pytest.raises(link.SetupAborted):
        await link.unless_aborted(abort, hanging_setup())
    assert cleaned == [True]

    async def quick():
        return "session"

    assert await link.unless_aborted(asyncio.Event(), quick()) == "session"
    # Our own cancellation (quit) still goes through, after the setup's clean-up.
    task = asyncio.ensure_future(link.unless_aborted(asyncio.Event(), hanging_setup()))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned == [True, True]


async def test_streaming_refuses_a_link_that_is_already_gone():
    device = types.SimpleNamespace(connections={1: object()})
    gone = FakeConnection(2)
    gone.peer_address = "AA:AA:AA:AA:AA:02/P"
    with pytest.raises(link.SetupAborted, match="no longer connected"):
        async with link.streaming(device, [FakeConnection(1), gone], link.LinkOptions()):
            pass


async def test_a_request_during_setup_ends_the_stream_quietly(monkeypatch, tmp_path):
    """Reconnect, audio mode, Quit ... while the stream is set up: a normal
    end (no failure towards a card restart), and the stream's listeners on
    the links are gone afterwards (our own disconnection logged "ended the
    link while the stream was starting (reason 0x16)")."""
    import contextlib

    svc = new_service(tmp_path)

    @contextlib.asynccontextmanager
    async def streaming(device, connections, options, report=None, transport=None, abort=None):
        svc.request_reconnect()  # from the tray, while setting up
        await asyncio.sleep(0)  # _release runs on the loop
        await link.unless_aborted(abort, asyncio.Event().wait())
        yield None

    monkeypatch.setattr(service.capture, "LoopbackCapture", FakeCapture)
    monkeypatch.setattr(link, "streaming", streaming)
    monkeypatch.setattr(svc, "_restore_output", lambda: "nothing to restore")
    connections = [FakeConnection(1), FakeConnection(2)]
    svc._loop = asyncio.get_running_loop()
    await asyncio.wait_for(svc._stream(None, None, connections, svc._options()), 2)
    assert svc._short_links == 0
    assert all(not c.listeners.get(FakeConnection.EVENT_DISCONNECTION) for c in connections)


async def test_an_earbud_put_away_while_waiting_for_the_other_is_not_busy(monkeypatch, tmp_path):
    """2026-12-10 23:11 (user's log): the left earbud went into the case, the
    right one reconnected and followed it 8 s later (0x15, power off). That
    is not "busy with a phone?": the count starts again."""
    monkeypatch.setattr(service, "SECOND_EARBUD_S", 0.05)
    device = types.SimpleNamespace(connections={})
    buds = [headphones.Headphones("Buds", [LEFT, RIGHT])]

    async def connects_then_put_away(_device, member, timeout, interrupt=None):
        await asyncio.sleep(0.01)
        if member != RIGHT:
            raise core.TimeoutError()  # in the case
        connection = FakeConnection(2)
        asyncio.get_running_loop().call_later(
            0.02, connection.emit, FakeConnection.EVENT_DISCONNECTION, POWER_OFF)
        return connection

    monkeypatch.setattr(link, "connect_member", connects_then_put_away)
    svc = new_service(tmp_path)
    svc._short_links = 1
    assert await asyncio.wait_for(svc._wait_for_earbuds(device, buds), 5) == []
    assert svc._short_links == 0
