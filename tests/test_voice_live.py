import asyncio
from threading import get_ident
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.orm import sessionmaker

from app.ai.types import LLMResponse
from app.services import call, conversation, customer, message
from app.services.ai import AIService

pytest.importorskip("aiortc")
pytest.importorskip("onnxruntime")
pytest.importorskip("faster_whisper")
pytest.importorskip("piper_tts")

from app.voice import live
from app.voice.media import CapturedPCM, OutboundAudioTrack
from app.voice.stt import Transcription
from app.voice.tts import SynthesizedAudio
from app.voice.vad import FRAME_SAMPLES, SpeechEvent


VOICE = b"\x00\x08" * FRAME_SAMPLES
SILENCE = bytes(len(VOICE))
REPLY = b"\x00\x10" * 960


class TestVAD:
    __test__ = False

    def __init__(self, event_loop_thread):
        assert get_ident() != event_loop_thread
        self.thread = event_loop_thread

    def reset(self):
        self.sample = 0
        self.speaking = False

    def process(self, frame):
        assert get_ident() != self.thread
        start = self.sample
        self.sample += FRAME_SAMPLES
        speaking = frame == VOICE
        if speaking == self.speaking:
            return []
        self.speaking = speaking
        return [SpeechEvent("start" if speaking else "end", start)]


@pytest.fixture
def context(migrated_engine):
    sessions = sessionmaker(migrated_engine, expire_on_commit=False)
    with sessions() as db:
        owner = customer.create_customer(db, name="Voice owner")
        other = customer.create_customer(db, name="Other customer")
        customer.set_voice_preferences(db, owner.id, voice_consent=True, voice_opt_out=False)
        target = conversation.create_conversation(db, channel="voice", customer_id=owner.id)
        unrelated = conversation.create_conversation(db, channel="voice", customer_id=other.id)
        call.create_call(db, conversation_id=target.id, direction="incoming")
        call.update_call_status(db, target.id, status="ringing")
        call.connect_call(db, target.id, accepted=True, media_ready=lambda: True)
    return sessions, target.id, owner.id, unrelated.id


async def make_voice(context, monkeypatch):
    sessions, conversation_id, owner_id, _ = context
    loop_thread = get_ident()
    stt = Mock(transcribe=AsyncMock(return_value=Transcription("Hello", "en", 1.0)))
    tts = Mock(synthesize=AsyncMock(return_value=SynthesizedAudio(REPLY, 48_000)))
    monkeypatch.setattr(live, "SileroVAD", lambda: TestVAD(loop_thread))
    monkeypatch.setattr(live, "_speech_models", lambda: (stt, tts))
    playback = OutboundAudioTrack()
    playback.enqueue = Mock(wraps=playback.enqueue)
    revoked = asyncio.Event()
    voice = live.VoiceMedia(conversation_id, owner_id, sessions, revoked, playback)
    provider = Mock(generate=AsyncMock(return_value=LLMResponse("Hello there")))
    ai = AIService(provider, session_factory=sessions, authorize=voice.authorize_db)
    await voice.start(ai)
    return voice, revoked, playback, stt, tts, provider


async def feed(voice, pts, *frames):
    for frame in frames:
        await voice.capture(CapturedPCM(frame, pts))
        pts += FRAME_SAMPLES
    return pts


def test_media_uses_bound_conversation_and_discards_barge_in_result(context, monkeypatch):
    async def exercise():
        sessions, conversation_id, _, other_id = context
        voice, _, playback, stt, tts, _ = await make_voice(context, monkeypatch)
        started, release = asyncio.Event(), asyncio.Event()

        async def transcribe(pcm):
            if pcm == VOICE:
                started.set()
                await release.wait()
            else:
                assert release.is_set()
            return stt.transcribe.return_value

        stt.transcribe.side_effect = transcribe
        try:
            pts = await feed(voice, 0, VOICE, SILENCE)
            await asyncio.wait_for(started.wait(), timeout=2)
            pts = await feed(voice, pts, VOICE, VOICE, SILENCE)
            stt.transcribe.assert_awaited_once_with(VOICE)
            release.set()
            await asyncio.wait_for(voice._output, timeout=3)
            assert stt.transcribe.await_count == 2
            tts.synthesize.assert_awaited_once_with("Hello there", language="en")
            playback.enqueue.assert_called_once_with(REPLY, 48_000)
            await feed(voice, pts, VOICE)
            frame = await playback.recv()
            assert bytes(frame.planes[0])[:len(REPLY)] == bytes(len(REPLY))
            with sessions() as db:
                assert [row.content for row in message.get_messages(db, conversation_id)] == [
                    "Hello", "Hello there"
                ]
                assert message.get_messages(db, other_id) == []
            with sessions() as db, db.begin():
                with pytest.raises(live.VoiceAccessError):
                    voice.authorize_db(db, other_id)
        finally:
            release.set()
            await voice.close()
            playback.stop()

    asyncio.run(exercise())


def test_closing_media_cancels_output_and_waits_for_running_inference(context, monkeypatch):
    async def exercise():
        sessions, conversation_id, _, _ = context
        voice, _, playback, stt, tts, provider = await make_voice(context, monkeypatch)
        started, release = asyncio.Event(), asyncio.Event()

        async def transcribe(_):
            started.set()
            await release.wait()
            return stt.transcribe.return_value

        stt.transcribe.side_effect = transcribe
        closing = None
        try:
            await feed(voice, 0, VOICE, SILENCE)
            await asyncio.wait_for(started.wait(), timeout=2)
            closing = asyncio.create_task(voice.close())
            await asyncio.sleep(0)
            assert not closing.done()
            release.set()
            await asyncio.wait_for(closing, timeout=2)
            provider.generate.assert_not_awaited()
            tts.synthesize.assert_not_awaited()
            playback.enqueue.assert_not_called()
            with sessions() as db:
                assert message.get_messages(db, conversation_id) == []
        finally:
            release.set()
            if closing is not None:
                await closing
            await voice.close()
            playback.stop()

    asyncio.run(exercise())


def test_revocation_during_mocked_ai_blocks_reply_persistence_and_playback(context, monkeypatch):
    async def exercise():
        sessions, conversation_id, owner_id, _ = context
        voice, revoked, playback, _, tts, provider = await make_voice(context, monkeypatch)
        started, release = asyncio.Event(), asyncio.Event()

        async def generate(_):
            started.set()
            await release.wait()
            return LLMResponse("Stale reply")

        provider.generate.side_effect = generate
        try:
            await feed(voice, 0, VOICE, SILENCE)
            await asyncio.wait_for(started.wait(), timeout=2)
            def revoke():
                with sessions() as db:
                    customer.set_voice_preferences(db, owner_id, voice_consent=True, voice_opt_out=True)

            await asyncio.to_thread(revoke)
            release.set()
            await asyncio.wait_for(voice._output, timeout=3)
            assert revoked.is_set()
            tts.synthesize.assert_not_awaited()
            playback.enqueue.assert_not_called()
            with sessions() as db:
                assert [row.content for row in message.get_messages(db, conversation_id)] == ["Hello"]
        finally:
            release.set()
            await voice.close()
            playback.stop()

    asyncio.run(exercise())
