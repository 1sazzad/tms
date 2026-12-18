import asyncio
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

pytest.importorskip("onnxruntime")
pytest.importorskip("faster_whisper")
pytest.importorskip("piper_tts")

from app.models.message import Message
from app.services import conversation
from app.services.ai import AIService
from app.voice.pipeline import VoiceBufferLimitError, VoicePipeline
from app.voice.stt import Transcription
from app.voice.tts import SynthesizedAudio
from app.voice.vad import FRAME_SAMPLES, SpeechEvent


VOICE = b"\x01\x00" * FRAME_SAMPLES
SILENCE = bytes(len(VOICE))


class FrameVAD:
    """Emit an endpoint after two silent frames, timestamped at the first."""

    def reset(self):
        self.sample = 0
        self.speaking = False
        self.silence = 0

    def process(self, frame):
        start = self.sample
        self.sample += FRAME_SAMPLES
        if frame == VOICE:
            self.silence = 0
            if not self.speaking:
                self.speaking = True
                return [SpeechEvent("start", start)]
        elif self.speaking:
            self.silence += 1
            if self.silence == 2:
                self.speaking = False
                return [SpeechEvent("end", start - FRAME_SAMPLES)]
        return []


@pytest.fixture
def setup(migrated_engine):
    sessions = sessionmaker(bind=migrated_engine, expire_on_commit=False)
    with sessions() as db:
        conversation_id = conversation.create_conversation(db, channel="voice").id
    provider = AsyncMock()
    ai = AIService(provider, session_factory=sessions)
    stt = AsyncMock()
    stt.transcribe.return_value = Transcription("  আমার ওয়ারেন্টি কত দিন?  ", "bn", 0.97)
    tts = AsyncMock()
    tts.synthesize.return_value = SynthesizedAudio(VOICE, 22050)
    return sessions, conversation_id, provider, ai, stt, tts


def read_messages(sessions, conversation_id):
    with sessions() as db:
        query = select(Message).where(Message.conversation_id == conversation_id).order_by(Message.id)
        return [(row.id, row.role, row.content) for row in db.scalars(query)]


def test_endpoint_trims_silence_and_reuses_real_ai_persistence(setup):
    sessions, conversation_id, provider, ai, stt, tts = setup
    pipeline = VoicePipeline(conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts)

    async def run():
        assert await pipeline.process(SILENCE + VOICE[:100]) == []
        assert await pipeline.process(VOICE[100:] + VOICE + SILENCE) == []
        return await pipeline.process(SILENCE)

    [turn] = asyncio.run(run())
    stt.transcribe.assert_awaited_once_with(VOICE * 2)
    tts.synthesize.assert_awaited_once_with(turn.reply.response.content, language="bn")
    provider.generate.assert_not_awaited()
    assert turn.audio == SynthesizedAudio(VOICE, 22050)
    assert read_messages(sessions, conversation_id) == [
        (turn.reply.user_message_id, "user", turn.transcript.text.strip()),
        (turn.reply.assistant_message_id, "assistant", turn.reply.response.content),
    ]


@pytest.mark.parametrize(("confidence", "reply_language"), [(0.9, "bn"), (0.2, "en")])
def test_detected_bangla_localizes_transliterated_reply_without_rewriting_history(
    setup, confidence, reply_language
):
    sessions, conversation_id, provider, ai, stt, tts = setup
    transcript = "amar warranty koto din"
    stt.transcribe.return_value = Transcription(transcript, "bn", confidence)
    pipeline = VoicePipeline(conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts)

    [turn] = asyncio.run(pipeline.process(VOICE + SILENCE * 2))

    assert turn.reply.policy.language == reply_language
    assert turn.reply.policy.route == "unknown_business"
    tts.synthesize.assert_awaited_once_with(turn.reply.response.content, language=reply_language)
    provider.generate.assert_not_awaited()
    assert read_messages(sessions, conversation_id)[0][2] == transcript


def test_empty_transcript_skips_persistence_and_other_sessions_keep_their_capture(setup):
    sessions, conversation_id, _, ai, stt, tts = setup
    first = VoicePipeline(conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts)
    second = VoicePipeline(conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts)
    stt.transcribe.return_value = Transcription("  ", "en", 0.8)

    async def run():
        await first.process(VOICE * 2)
        assert await second.process(VOICE + SILENCE * 2) == []
        assert await first.process(SILENCE * 2) == []

    asyncio.run(run())
    assert [call.args[0] for call in stt.transcribe.await_args_list] == [VOICE, VOICE * 2]
    tts.synthesize.assert_not_awaited()
    assert read_messages(sessions, conversation_id) == []


def test_cancellation_propagates_and_resets_capture(setup):
    sessions, conversation_id, _, ai, stt, tts = setup
    pipeline = VoicePipeline(conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts)

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def blocked(_):
            started.set()
            await release.wait()
            return stt.transcribe.return_value

        stt.transcribe.side_effect = blocked
        task = asyncio.create_task(pipeline.process(VOICE + SILENCE * 2 + VOICE[:100]))
        await started.wait()
        assert await pipeline.process(SILENCE) == []
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert read_messages(sessions, conversation_id) == []

        stt.transcribe.side_effect = None
        release.set()
        assert await pipeline.process(SILENCE * 2) == []
        assert len(await pipeline.process(VOICE + SILENCE * 2)) == 1
        stt.transcribe.assert_awaited_with(VOICE)

    asyncio.run(run())


def test_chunk_and_utterance_limits_leave_pipeline_reusable(setup):
    _, conversation_id, _, ai, stt, tts = setup
    pipeline = VoicePipeline(
        conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts, max_utterance_seconds=1
    )

    async def run():
        with pytest.raises(ValueError, match="one second"):
            await pipeline.process(VOICE * 32)
        assert await pipeline.process(VOICE * 31) == []
        with pytest.raises(VoiceBufferLimitError):
            await pipeline.process(VOICE)
        stt.transcribe.assert_not_awaited()
        assert len(await pipeline.process(VOICE + SILENCE * 2)) == 1

    asyncio.run(run())


def test_tts_error_propagates_without_undoing_saved_messages(setup):
    sessions, conversation_id, _, ai, stt, tts = setup
    pipeline = VoicePipeline(conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts)
    tts.synthesize.side_effect = RuntimeError("speaker unavailable")

    async def run():
        with pytest.raises(RuntimeError, match="speaker unavailable"):
            await pipeline.process(VOICE + SILENCE * 2)
        assert len(read_messages(sessions, conversation_id)) == 2
        tts.synthesize.side_effect = None
        assert len(await pipeline.process(VOICE + SILENCE * 2)) == 1

    asyncio.run(run())
    assert len(read_messages(sessions, conversation_id)) == 4


def test_barge_in_during_stt_keeps_new_capture_and_serializes_work(setup):
    sessions, conversation_id, _, ai, stt, tts = setup
    pipeline = VoicePipeline(conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts)

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def transcribe(pcm):
            if pcm == VOICE:
                started.set()
                await release.wait()
            else:
                assert release.is_set()
            return stt.transcribe.return_value

        stt.transcribe.side_effect = transcribe
        first = asyncio.create_task(pipeline.process(VOICE + SILENCE * 2))
        await started.wait()
        old_generation = pipeline.generation
        assert await pipeline.process(VOICE * 2) == []
        assert pipeline.generation != old_generation
        second = asyncio.create_task(pipeline.process(SILENCE * 2))
        await asyncio.sleep(0)
        stt.transcribe.assert_awaited_once_with(VOICE)
        release.set()

        assert await first == []
        [turn] = await second
        assert turn.generation == pipeline.generation
        stt.transcribe.assert_awaited_with(VOICE * 2)
        assert len(read_messages(sessions, conversation_id)) == 2

    asyncio.run(run())


def test_barge_in_during_tts_drops_stale_audio_and_keeps_committed_turn(setup):
    sessions, conversation_id, _, ai, stt, tts = setup
    interrupted = asyncio.Event()
    pipeline = VoicePipeline(
        conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts,
        on_interrupt=interrupted.set,
    )

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def synthesize(*args, **kwargs):
            started.set()
            await release.wait()
            return tts.synthesize.return_value

        tts.synthesize.side_effect = synthesize
        first = asyncio.create_task(pipeline.process(VOICE + SILENCE * 2))
        await started.wait()
        saved = read_messages(sessions, conversation_id)
        assert len(saved) == 2
        interrupted.clear()
        second = asyncio.create_task(pipeline.process(VOICE * 2 + SILENCE * 2))
        await interrupted.wait()
        stt.transcribe.assert_awaited_once()
        release.set()

        assert await first == []
        [turn] = await second
        assert read_messages(sessions, conversation_id)[:2] == saved
        assert len(read_messages(sessions, conversation_id)) == 4
        pipeline.interrupt()
        assert turn.generation != pipeline.generation

    asyncio.run(run())


def test_barge_in_waits_for_ai_persistence_before_next_inference(setup, monkeypatch):
    sessions, conversation_id, _, ai, stt, tts = setup
    interrupted = asyncio.Event()
    pipeline = VoicePipeline(
        conversation_id, vad=FrameVAD(), stt=stt, ai=ai, tts=tts,
        on_interrupt=interrupted.set,
    )
    generate_reply = ai.generate_reply

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def delayed_reply(*args, **kwargs):
            if not started.is_set():
                started.set()
                await release.wait()
            return await generate_reply(*args, **kwargs)

        monkeypatch.setattr(ai, "generate_reply", delayed_reply)
        first = asyncio.create_task(pipeline.process(VOICE + SILENCE * 2))
        await started.wait()
        interrupted.clear()
        second = asyncio.create_task(pipeline.process(VOICE + SILENCE * 2))
        await interrupted.wait()
        stt.transcribe.assert_awaited_once()
        release.set()

        assert await first == []
        assert len(await second) == 1
        tts.synthesize.assert_awaited_once()
        assert [role for _, role, _ in read_messages(sessions, conversation_id)] == [
            "user", "assistant", "user", "assistant",
        ]

    asyncio.run(run())
