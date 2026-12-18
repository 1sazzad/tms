import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError as SettingsError

from app.core.config import Settings
from app.services.exceptions import ValidationError
from app.schemas.signaling import IceCandidate


def test_ice_configuration_validates_supported_servers_and_hides_credentials():
    config = Settings(_env_file=None, ICE_SERVERS=[
        {"urls": "stun:stun.example.test:3478"},
        {
            "urls": "turns:turn.example.test?transport=tcp",
            "username": "relay-user",
            "credential": "relay-password",
        },
    ])
    assert "relay-password" not in repr(config)
    assert "ICE_SERVERS" not in config.model_dump()
    for servers in (
        [{"urls": "https://stun.example.test"}],
        [{"urls": "stun:stun.example.test:65536"}],
        [{"urls": "turn:turn.example.test"}],
        [{"urls": "turns:turn.example.test?transport=udp", "username": "u", "credential": "p"}],
        [{"urls": "stun:one.example.test"}, {"urls": "stun:two.example.test"}],
    ):
        with pytest.raises(SettingsError):
            Settings(_env_file=None, ICE_SERVERS=servers)


@pytest.mark.parametrize("extra", ["video", "data"])
def test_peer_rejects_offers_containing_non_audio_sections(extra):
    aiortc = pytest.importorskip("aiortc")
    from app.voice.peer import AudioPeer

    async def exercise():
        client = aiortc.RTCPeerConnection(aiortc.RTCConfiguration(iceServers=[]))
        server = AudioPeer([], asyncio.Event())
        try:
            client.addTransceiver("audio", direction="sendonly")
            if extra == "video":
                client.addTransceiver("video", direction="sendonly")
            else:
                client.createDataChannel("chat")
            offer = await client.createOffer()
            with pytest.raises(ValidationError, match="one audio section"):
                await server.answer(offer.sdp)
            assert server.state == "new"
        finally:
            await client.close()
            await server.close()

    asyncio.run(exercise())


def test_configured_ice_servers_reach_aiortc_and_close_only_once(monkeypatch):
    pytest.importorskip("aiortc")
    from app.voice import peer

    connection = Mock(close=AsyncMock())
    factory = Mock(return_value=connection)
    monkeypatch.setattr(peer, "RTCPeerConnection", factory)
    config = Settings(_env_file=None, ICE_SERVERS=[
        {"urls": "stun:stun.example.test"},
        {"urls": "turn:turn.example.test", "username": "user", "credential": "secret"},
    ])

    async def exercise():
        media = peer.AudioPeer(config.ICE_SERVERS, asyncio.Event())
        servers = factory.call_args.args[0].iceServers
        assert [server.urls for server in servers] == [
            "stun:stun.example.test", "turn:turn.example.test"
        ]
        assert (servers[1].username, servers[1].credential) == ("user", "secret")
        await asyncio.gather(media.close(), media.close())
        await media.close()

    asyncio.run(exercise())
    connection.close.assert_awaited_once()


def test_private_ice_trickle_is_not_passed_to_transport_by_default(monkeypatch):
    pytest.importorskip("aiortc")
    from app.voice import peer

    transport = Mock(addIceCandidate=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr(peer, "RTCPeerConnection", Mock(return_value=transport))
    monkeypatch.setattr(peer.settings, "WEBRTC_ALLOW_PRIVATE_ICE", False)

    async def exercise():
        media = peer.AudioPeer([], asyncio.Event())
        media._mid = "audio"
        try:
            for address in ("127.0.0.1", "10.1.2.3", "::ffff:127.0.0.1", "device.local"):
                await media.add_ice(IceCandidate(
                    type="webrtc.ice_candidate", conversation_id=1, sdpMid="audio",
                    candidate=f"candidate:1 1 udp 1 {address} 12345 typ host",
                ))
            transport.addIceCandidate.assert_not_awaited()
            await media.add_ice(IceCandidate(
                type="webrtc.ice_candidate", conversation_id=1, sdpMid="audio",
                candidate="candidate:2 1 udp 1 8.8.8.8 12345 typ srflx",
            ))
            transport.addIceCandidate.assert_awaited_once()
        finally:
            await media.close()

    asyncio.run(exercise())
