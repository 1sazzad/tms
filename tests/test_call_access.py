import asyncio
import logging
import struct
from contextlib import contextmanager
from hashlib import sha256
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from app.core.config import Settings, settings
from app.api import signaling
from app.db.session import get_db
from app.main import app
from app.schemas.signaling import MAX_SIGNAL_BYTES
from app.services import call, conversation, customer, message


OWNER = "01" * 32
OTHER = "02" * 32
OPERATOR = "03" * 32
UNKNOWN = "04" * 32
TRANSCRIPT = "Private voice transcript"
LOOPBACK = ("127.0.0.1", 50000)
GRANTED = {"voice_consent": True, "voice_opt_out": False}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def preferences_url(client, voice):
    owner_id = client.get(
        f"/api/v1/conversations/{voice}", headers=bearer(OWNER)
    ).json()["customer_id"]
    return f"/api/v1/customers/{owner_id}/voice-preferences"


def set_call_status(client, voice, status):
    return client.patch(
        f"/api/v1/calls/{voice}/status", headers=bearer(OPERATOR), json={"status": status}
    )


@pytest.fixture
def call_access(migrated_engine, monkeypatch):
    sessions = sessionmaker(migrated_engine, expire_on_commit=False)
    with sessions() as db:
        owner = customer.create_customer(db, name="Owner")
        other = customer.create_customer(db, name="Other")
        voice = conversation.create_conversation(db, customer_id=owner.id, channel="voice")
        uncalled = conversation.create_conversation(db, customer_id=owner.id, channel="voice")
        call.create_call(db, conversation_id=voice.id, direction="incoming")
        message.create_message(db, conversation_id=voice.id, role="user", content=TRANSCRIPT)

    def isolated_db():
        with sessions() as db:
            yield db

    credentials = {
        sha256(token.encode()).hexdigest(): account
        for token, account in ((OWNER, owner.id), (OTHER, other.id), (OPERATOR, "operator"))
    }
    monkeypatch.setattr(settings, "AUTH_TOKEN_DIGESTS", credentials)
    monkeypatch.setitem(app.dependency_overrides, get_db, isolated_db)
    with TestClient(app, client=LOOPBACK) as client:
        yield client, voice.id, uncalled.id


def test_call_and_transcript_require_authentication_and_ownership(call_access):
    client, voice, _ = call_access
    path = f"/api/v1/conversations/{voice}"
    for url in (f"/api/v1/calls/{voice}", path, f"{path}/messages"):
        assert client.get(url, params={"token": OWNER}).status_code == 401
        assert client.get(url, headers=bearer(UNKNOWN)).status_code == 401
        assert client.get(url, headers=bearer(OTHER)).status_code == 404
        assert client.get(url, headers=bearer(OWNER)).status_code == 200

    assert client.post(f"{path}/chat", json={"content": "Hello"}).status_code == 401
    assert client.post(
        f"{path}/chat", headers=bearer(OTHER), json={"content": "Hello"}
    ).status_code == 404
    assert client.post(
        f"{path}/messages", headers=bearer(OWNER), json={"role": "assistant", "content": "Forged"}
    ).status_code == 403
    history = client.get(
        f"{path}/messages", headers=bearer(OWNER)
    )
    assert history.headers["cache-control"] == "no-store"
    assert [row["content"] for row in history.json()] == [TRANSCRIPT]


def test_operator_controls_outgoing_calls_and_status(call_access):
    client, voice, uncalled = call_access
    path = "/api/v1/calls"
    payload = {"conversation_id": uncalled, "direction": "outgoing"}
    assert client.post(path, headers=bearer(OWNER), json=payload).status_code == 403
    assert client.post(
        path, headers=bearer(OTHER), json={**payload, "direction": "incoming"}
    ).status_code == 404
    assert client.put(
        preferences_url(client, voice), headers=bearer(OWNER), json=GRANTED
    ).status_code == 200
    assert client.post(path, headers=bearer(OPERATOR), json=payload).status_code == 201
    for token in (OWNER, OTHER):
        assert client.patch(
            f"{path}/{voice}/status", headers=bearer(token), json={"status": "ringing"}
        ).status_code == 403
    assert client.patch(
        f"{path}/{voice}/status", headers=bearer(OPERATOR), json={"status": "ringing"}
    ).status_code == 200


def test_authentication_fails_closed_and_rejects_duplicate_headers(call_access, monkeypatch):
    client, voice, _ = call_access
    url = f"/api/v1/calls/{voice}"
    duplicate = [("Authorization", f"Bearer {token}") for token in (OWNER, OPERATOR)]
    assert client.get(url, headers=duplicate).status_code == 401
    monkeypatch.setattr(settings, "AUTH_TOKEN_DIGESTS", {})
    denied = client.get(url, headers=bearer(OWNER))
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"] == "Bearer"
    assert OWNER not in denied.text


def test_websocket_authorizes_before_accepting_and_omits_transcript(call_access):
    client, voice, _ = call_access
    url = f"/ws/v1?conversation_id={voice}"
    for headers, expected in (({}, 401), (bearer(UNKNOWN), 401), (bearer(OTHER), 404)):
        with pytest.raises(WebSocketDenialResponse) as denied:
            with client.websocket_connect(f"{url}&token={OWNER}", headers=headers):
                pytest.fail("Unauthorized WebSocket was accepted")
        assert denied.value.status_code == expected
        assert OWNER not in denied.value.text and UNKNOWN not in denied.value.text

    with TestClient(app, client=("203.0.113.8", 50000)) as remote:
        with pytest.raises(WebSocketDenialResponse) as denied:
            with remote.websocket_connect(url, headers=bearer(OWNER)):
                pytest.fail("Remote WebSocket was accepted")
        assert denied.value.status_code == 403

    with client.websocket_connect(url, headers=bearer(OWNER)) as socket:
        snapshot = socket.receive_json()
        assert snapshot["conversation_id"] == voice
        assert snapshot["status"] == "pending"
        assert TRANSCRIPT not in str(snapshot)
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 1000


@pytest.mark.usefixtures("call_access")
def test_credentials_are_omitted_from_configuration_and_websocket_logs(caplog):
    config = Settings(_env_file=None, AUTH_TOKEN_DIGESTS=settings.AUTH_TOKEN_DIGESTS)
    assert "AUTH_TOKEN_DIGESTS" not in repr(config)
    assert "AUTH_TOKEN_DIGESTS" not in config.model_dump()

    with caplog.at_level(1):
        logging.getLogger("uvicorn.error").info(
            '%s - "WebSocket %s" [accepted]', LOOPBACK, f"/ws/v1?token={OWNER}"
        )
        logging.getLogger("uvicorn.asgi").log(5, "ASGI scope %s", bearer(OWNER))
    assert "/ws/v1" in caplog.text
    assert OWNER not in caplog.text


def test_voice_preferences_are_customer_controlled_and_fail_closed(call_access):
    client, voice, uncalled = call_access
    url = preferences_url(client, voice)
    create_outgoing = {"conversation_id": uncalled, "direction": "outgoing"}
    assert client.get(url).status_code == 401
    assert client.get(url, headers=bearer(OTHER)).status_code == 404
    assert client.put(url, headers=bearer(OTHER), json=GRANTED).status_code == 404
    assert client.put(url, headers=bearer(OPERATOR), json=GRANTED).status_code == 403
    assert client.get(url, headers=bearer(OWNER)).json() == {
        "voice_consent": False, "voice_opt_out": False
    }
    assert client.post(
        "/api/v1/calls", headers=bearer(OPERATOR), json=create_outgoing
    ).status_code == 409

    for preferences in (GRANTED, {**GRANTED, "voice_opt_out": True}):
        assert client.put(url, headers=bearer(OWNER), json=preferences).json() == preferences
        assert client.get(url, headers=bearer(OWNER)).json() == preferences
        if preferences == GRANTED:
            assert client.post(
                "/api/v1/calls", headers=bearer(OPERATOR), json=create_outgoing
            ).status_code == 201

    assert set_call_status(client, uncalled, "ringing").status_code == 409
    assert set_call_status(client, voice, "ringing").status_code == 200
    assert set_call_status(client, voice, "connected").status_code == 409


@pytest.mark.parametrize("revoked", [
    {"voice_consent": False, "voice_opt_out": False},
    {"voice_consent": True, "voice_opt_out": True},
])
def test_revocation_notifies_active_sessions_and_blocks_reactivation(call_access, migrated_engine, revoked):
    client, voice, _ = call_access
    url = preferences_url(client, voice)
    socket_url = f"/ws/v1?conversation_id={voice}"
    assert client.put(url, headers=bearer(OWNER), json=GRANTED).status_code == 200
    assert set_call_status(client, voice, "ringing").status_code == 200
    with sessionmaker(migrated_engine)() as db:
        call.connect_call(db, voice, accepted=True, media_ready=lambda: True)

    with client.websocket_connect(socket_url, headers=bearer(OWNER)) as owner_socket:
        with client.websocket_connect(socket_url, headers=bearer(OPERATOR)) as operator_socket:
            sockets = (owner_socket, operator_socket)
            for socket in sockets:
                assert socket.receive_json()["status"] == "connected"
            assert client.put(url, headers=bearer(OWNER), json=revoked).status_code == 200
            for socket in sockets:
                assert socket.receive_json() == {"type": "call.revoked"}
                with pytest.raises(WebSocketDisconnect) as closed:
                    socket.receive_json()
                assert closed.value.code == 1008

    with pytest.raises(WebSocketDenialResponse) as denied:
        with client.websocket_connect(socket_url, headers=bearer(OWNER)):
            pytest.fail("Revoked WebSocket was accepted")
    assert denied.value.status_code == 409


def command(socket, event, conversation_id, **payload):
    socket.send_json({"type": event, "conversation_id": conversation_id, **payload})


def receive_event(socket, event, conversation_id):
    data = socket.receive_json()
    assert data["type"] == event
    assert data["conversation_id"] == conversation_id
    return data


def ready(socket):
    assert socket.receive_json() == {"type": "signaling.ready"}


def grant_voice(client, voice):
    assert client.put(
        preferences_url(client, voice), headers=bearer(OWNER), json=GRANTED
    ).status_code == 200


@contextmanager
def audio_browser(client, monkeypatch):
    aiortc = pytest.importorskip("aiortc")
    monkeypatch.setattr("aioice.ice.get_host_addresses", lambda **_: ["127.0.0.1"])
    monkeypatch.setattr(settings, "WEBRTC_ALLOW_PRIVATE_ICE", True)

    class Microphone(aiortc.AudioStreamTrack):
        speech_frames = 0

        async def recv(self):
            frame = await super().recv()
            if self.speech_frames:
                self.speech_frames -= 1
                tone = struct.pack("<16h", *([6000] * 8 + [-6000] * 8))
                frame.planes[0].update(tone * (frame.samples // 16))
            return frame

    async def prepare():
        browser = aiortc.RTCPeerConnection(aiortc.RTCConfiguration(iceServers=[]))
        browser.addTrack(Microphone())
        await browser.setLocalDescription(await browser.createOffer())
        return browser

    browser = client.portal.call(prepare)
    try:
        yield browser, aiortc
    finally:
        client.portal.call(browser.close)


def test_inbound_signaling_negotiates_audio_and_ends_connected_call(call_access, monkeypatch):
    client, voice, uncalled = call_access
    monkeypatch.setattr(signaling, "SETUP_TIMEOUT_SECONDS", 5)
    pytest.importorskip("aiortc")
    pytest.importorskip("onnxruntime")
    pytest.importorskip("faster_whisper")
    pytest.importorskip("piper_tts")
    from app.voice import live
    from app.voice.stt import Transcription
    from app.voice.tts import SynthesizedAudio
    from app.voice.vad import FRAME_SAMPLES, SpeechEvent

    class LevelVAD:
        def reset(self):
            self.sample = 0
            self.speaking = False

        def process(self, pcm):
            speaking = max(abs(sample) for (sample,) in struct.iter_unpack("<h", pcm)) > 1000
            pts = self.sample
            self.sample += FRAME_SAMPLES
            if speaking == self.speaking:
                return []
            self.speaking = speaking
            return [SpeechEvent("start" if speaking else "end", pts)]

    stt = Mock(transcribe=AsyncMock(return_value=Transcription("Warranty question", "en", 1.0)))
    tone = struct.pack("<48h", *([6000] * 24 + [-6000] * 24))
    tts = Mock(synthesize=AsyncMock(return_value=SynthesizedAudio(tone * 400, 48_000)))
    monkeypatch.setattr(live, "SileroVAD", LevelVAD)
    monkeypatch.setattr(live, "_speech_models", lambda: (stt, tts))
    monkeypatch.setattr("app.voice.peer.MAX_ICE_CANDIDATES", 1)
    grant_voice(client, voice)
    with pytest.raises(WebSocketDenialResponse) as denied:
        with client.websocket_connect("/ws/v1"):
            pytest.fail("Unauthenticated signaling connection accepted")
    assert denied.value.status_code == 401
    with (
        audio_browser(client, monkeypatch) as (browser, aiortc),
        client.websocket_connect("/ws/v1", headers=bearer(OWNER)) as owner,
        client.websocket_connect("/ws/v1", headers=bearer(OPERATOR)) as operator,
        client.websocket_connect("/ws/v1", headers=bearer(OTHER)) as other,
    ):
        for socket in (owner, operator, other):
            ready(socket)
        command(other, "call.start", uncalled)
        assert other.receive_json() == {"type": "error", "detail": "Conversation not found"}
        command(owner, "call.start", uncalled)
        receive_event(owner, "call.ringing", uncalled)
        assert receive_event(operator, "call.incoming", uncalled)["direction"] == "incoming"

        command(owner, "call.accept", uncalled)
        assert owner.receive_json()["type"] == "error"
        command(owner, "webrtc.offer", uncalled, sdp="v=0\r\n")
        assert owner.receive_json()["type"] == "error"
        command(operator, "call.accept", uncalled)
        for socket in (owner, operator):
            receive_event(socket, "call.accepted", uncalled)

        command(other, "webrtc.offer", uncalled, sdp="v=0\r\n")
        assert other.receive_json() == {"type": "error", "detail": "Signaling session not found"}
        offer_lines = browser.localDescription.sdp.splitlines()
        candidate = next(line.removeprefix("a=") for line in offer_lines if line.startswith("a=candidate:"))
        offer = "\r\n".join(
            line for line in offer_lines
            if not line.startswith("a=candidate:") and line != "a=end-of-candidates"
        ) + "\r\n"
        command(operator, "webrtc.offer", uncalled, sdp=offer)
        assert operator.receive_json()["detail"] == "Only the customer may negotiate audio"
        command(owner, "webrtc.ice_candidate", uncalled, candidate=None)
        assert owner.receive_json()["detail"] == "Send an audio offer before ICE"
        command(owner, "webrtc.offer", uncalled, sdp=offer)
        answer = receive_event(owner, "webrtc.answer", uncalled)["sdp"]
        assert "a=sendrecv" in answer
        assert "a=candidate:" in answer
        command(owner, "webrtc.ice_candidate", uncalled, candidate=candidate, sdpMid="video")
        assert owner.receive_json()["detail"] == "ICE candidate must target the audio section"
        command(owner, "webrtc.ice_candidate", uncalled, candidate=candidate, sdpMLineIndex=0)
        command(owner, "webrtc.ice_candidate", uncalled, candidate=candidate, sdpMLineIndex=0)
        assert owner.receive_json()["detail"] == "ICE candidate limit reached"
        command(owner, "webrtc.ice_candidate", uncalled, candidate=None)
        client.portal.call(browser.setRemoteDescription, aiortc.RTCSessionDescription(answer, "answer"))
        for socket in (owner, operator):
            receive_event(socket, "call.connected", uncalled)
        media = client.portal.call(lambda: app.state.signaling.active.media)
        client.portal.call(setattr, browser.getSenders()[0].track, "speech_frames", 12)

        async def receive_audio():
            track = browser.getTransceivers()[0].receiver.track
            async with asyncio.timeout(5):
                while True:
                    frame = await track.recv()
                    if any(
                        abs(sample) > 1000
                        for (sample,) in struct.iter_unpack("<h", bytes(frame.planes[0]))
                    ):
                        return frame

        try:
            received = client.portal.call(receive_audio)
        except TimeoutError:
            pytest.fail(f"Playback timed out after {stt.transcribe.await_count} STT and {tts.synthesize.await_count} TTS calls")
        assert received.sample_rate == 48_000
        stt.transcribe.assert_awaited()
        tts.synthesize.assert_awaited()
        transcript = client.get(
            f"/api/v1/conversations/{uncalled}/messages", headers=bearer(OWNER)
        ).json()
        assert transcript[0]["content"] == "Warranty question"
        assert transcript[1]["role"] == "assistant"
        assert client.get(f"/api/v1/calls/{uncalled}", headers=bearer(OWNER)).json()["status"] == "connected"
        assert set_call_status(client, uncalled, "connected").status_code == 409
        assert set_call_status(client, voice, "ringing").status_code == 409
        synthesizing, release = asyncio.Event(), asyncio.Event()
        active = client.portal.call(lambda: app.state.signaling.active)

        async def delayed_reply(*_args, **_kwargs):
            synthesizing.set()
            await release.wait()
            return tts.synthesize.return_value

        tts.synthesize.side_effect = delayed_reply
        with client.websocket_connect(
            f"/ws/v1?conversation_id={uncalled}", headers=bearer(OWNER)
        ) as observer:
            assert observer.receive_json()["status"] == "connected"
            try:
                client.portal.call(setattr, browser.getSenders()[0].track, "speech_frames", 12)
                client.portal.call(asyncio.wait_for, synthesizing.wait(), 5)
                command(owner, "call.end", uncalled)
                for socket in (owner, operator):
                    receive_event(socket, "call.ended", uncalled)
                assert observer.receive_json() == {"type": "call.ended"}
                with pytest.raises(WebSocketDisconnect) as closed:
                    observer.receive_json()
                assert closed.value.code == 1000
                assert media.state == "closed"
                assert media.playback.readyState == "ended"
                assert not active.finalizer.done()
            finally:
                client.portal.call(release.set)
            client.portal.call(media.close)
    assert client.get(f"/api/v1/calls/{uncalled}", headers=bearer(OWNER)).json()["status"] == "completed"


def test_outbound_requires_operator_consent_and_online_recipient_and_can_be_rejected(call_access):
    client, voice, uncalled = call_access
    with client.websocket_connect("/ws/v1", headers=bearer(OPERATOR)) as operator:
        ready(operator)
        command(operator, "call.invite", uncalled)
        assert operator.receive_json()["detail"] == "Call recipient is unavailable"
        with client.websocket_connect("/ws/v1", headers=bearer(OWNER)) as owner:
            ready(owner)
            command(owner, "call.invite", uncalled)
            assert owner.receive_json()["type"] == "error"
            for preferences in (None, {**GRANTED, "voice_opt_out": True}):
                if preferences:
                    assert client.put(
                        preferences_url(client, voice), headers=bearer(OWNER), json=preferences
                    ).status_code == 200
                command(operator, "call.invite", uncalled)
                assert operator.receive_json()["detail"] == "Customer voice permission is required"
            grant_voice(client, voice)
            command(operator, "call.invite", uncalled)
            receive_event(operator, "call.ringing", uncalled)
            assert receive_event(owner, "call.incoming", uncalled)["direction"] == "outgoing"
            command(owner, "call.reject", uncalled)
            receive_event(operator, "call.rejected", uncalled)
            receive_event(owner, "call.rejected", uncalled)
    assert client.get(f"/api/v1/calls/{uncalled}", headers=bearer(OWNER)).json()["status"] == "cancelled"


def test_signaling_limits_and_disconnect_cleanup(call_access):
    client, voice, uncalled = call_access
    grant_voice(client, voice)
    second = client.post(
        "/api/v1/conversations",
        headers=bearer(OWNER),
        json={
            "channel": "voice",
            "customer_id": client.get(
                f"/api/v1/conversations/{voice}", headers=bearer(OWNER)
            ).json()["customer_id"],
        },
    ).json()["id"]
    with client.websocket_connect("/ws/v1", headers=bearer(OPERATOR)) as operator:
        ready(operator)
        with client.websocket_connect("/ws/v1", headers=bearer(OWNER)) as owner:
            ready(owner)
            with pytest.raises(WebSocketDenialResponse) as denied:
                with client.websocket_connect("/ws/v1", headers=bearer(OWNER)):
                    pytest.fail("Duplicate signaling connection accepted")
            assert denied.value.status_code == 409

            command(owner, "call.start", uncalled)
            receive_event(owner, "call.ringing", uncalled)
            receive_event(operator, "call.incoming", uncalled)
            command(operator, "call.invite", second)
            assert operator.receive_json()["detail"] == "Another call is active"
            command(owner, "call.end", uncalled, token=UNKNOWN)
            assert owner.receive_json() == {"type": "error", "detail": "Invalid signaling message"}
            owner.send_text("x" * (MAX_SIGNAL_BYTES + 1))
            with pytest.raises(WebSocketDisconnect) as closed:
                owner.receive_json()
            assert closed.value.code == 1009
        receive_event(operator, "call.ended", uncalled)
        with client.websocket_connect("/ws/v1", headers=bearer(OWNER)) as owner:
            ready(owner)
            command(owner, "call.start", second)
            receive_event(owner, "call.ringing", second)
            receive_event(operator, "call.incoming", second)


@pytest.mark.parametrize("lose_permission", [False, True])
def test_invitation_timeout_or_revocation_releases_signaling_session(
    call_access, monkeypatch, lose_permission
):
    client, voice, uncalled = call_access
    if not lose_permission:
        monkeypatch.setattr(signaling, "SETUP_TIMEOUT_SECONDS", 0.1)
    grant_voice(client, voice)
    with (
        client.websocket_connect("/ws/v1", headers=bearer(OWNER)) as owner,
        client.websocket_connect("/ws/v1", headers=bearer(OPERATOR)) as operator,
    ):
        ready(owner)
        ready(operator)
        command(operator, "call.invite", uncalled)
        receive_event(owner, "call.incoming", uncalled)
        receive_event(operator, "call.ringing", uncalled)
        event = "call.timeout"
        if lose_permission:
            command(owner, "call.accept", uncalled)
            receive_event(operator, "call.accepted", uncalled)
            receive_event(owner, "call.accepted", uncalled)
            with audio_browser(client, monkeypatch) as (browser, _):
                command(owner, "webrtc.offer", uncalled, sdp=browser.localDescription.sdp)
                receive_event(owner, "webrtc.answer", uncalled)
                media = client.portal.call(lambda: app.state.signaling.active.media)
                assert client.put(
                    preferences_url(client, voice),
                    headers=bearer(OWNER),
                    json={**GRANTED, "voice_opt_out": True},
                ).status_code == 200
            event = "call.revoked"
        receive_event(owner, event, uncalled)
        receive_event(operator, event, uncalled)
        if lose_permission:
            assert media.state == "closed"
        expected = "cancelled" if lose_permission else "missed"
        assert client.get(
            f"/api/v1/calls/{uncalled}", headers=bearer(OWNER)
        ).json()["status"] == expected
