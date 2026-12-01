import asyncio
import types

from bumble.profiles import mcp

from leaudio import controls
from leaudio.ascs_client import streaming_contexts_metadata

Op = mcp.MediaControlPointOpcode


class FakeMedia:
    def __init__(self):
        self.calls = []
        self.current = mcp.MediaState.PAUSED

    async def state(self):
        return self.current

    async def command(self, opcode):
        self.calls.append(opcode)
        if opcode == Op.PLAY:
            self.current = mcp.MediaState.PLAYING
        elif opcode == Op.PAUSE:
            self.current = mcp.MediaState.PAUSED
        return controls.RESULT_SUCCESS


class FakeDevice:
    def __init__(self):
        self.sent = []

    async def notify_subscriber(self, _connection, characteristic, value=None):
        self.sent.append((characteristic, value))

    async def notify_subscribers(self, characteristic, value=None):
        self.sent.append((characteristic, characteristic.value))


async def test_play_button_reaches_windows_and_earbuds_learn_the_new_state():
    media, device = FakeMedia(), FakeDevice()
    server = controls.MediaControlServer(media)
    server.device = device
    server.settle_s = 0.0
    connection = types.SimpleNamespace(device=device)
    await server.on_media_control_point(connection, bytes([Op.PLAY]))
    assert media.calls == [] and device.sent == []  # the write is answered before anything runs
    await asyncio.gather(*server.pending)
    assert media.calls == [Op.PLAY]
    assert device.sent[0] == (server.media_control_point_characteristic, bytes([Op.PLAY, 1]))
    assert device.sent[1] == (server.media_state_characteristic, bytes([mcp.MediaState.PLAYING]))
    assert server.commands == ["PLAY"]


async def test_a_failing_player_does_not_reach_the_earbuds_write(caplog):
    class BrokenMedia(FakeMedia):
        async def state(self):
            raise OSError("the media session went away")

    media, device = BrokenMedia(), FakeDevice()
    server = controls.MediaControlServer(media)
    server.settle_s = 0.0
    connection = types.SimpleNamespace(device=device)
    await server.on_media_control_point(connection, bytes([Op.NEXT_TRACK]))
    await server.on_media_control_point(connection, bytes([Op.PAUSE]))
    await asyncio.gather(*server.pending)
    assert media.calls == [Op.NEXT_TRACK, Op.PAUSE]  # in order, the failure only logged
    assert "media command" in caplog.text


async def test_initial_values_the_earbuds_read():
    server = controls.MediaControlServer(FakeMedia())
    supported = int.from_bytes(server.media_control_point_opcodes_supported_characteristic.value, "little")
    assert supported & mcp.MediaControlPointOpcodeSupported.NEXT_TRACK
    assert server.content_control_id_characteristic.value == bytes([controls.CCID])
    assert server.media_state_characteristic.value == bytes([mcp.MediaState.PAUSED])


async def test_unsupported_command_is_refused_without_a_player():
    media = controls.WindowsMedia()
    assert await media.command(Op.GOTO_GROUP) == controls.RESULT_NOT_SUPPORTED


def test_enable_metadata_names_our_media_control_service():
    assert streaming_contexts_metadata(0x0004) == bytes([3, 0x02, 0x04, 0x00])
    assert streaming_contexts_metadata(0x0004, (controls.CCID,)) == bytes([3, 0x02, 0x04, 0x00, 2, 0x05, 1])
