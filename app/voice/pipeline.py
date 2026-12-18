"""Process one conversation's PCM stream through the shared AI reply service."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from app.schemas.message import MessageCreateBody
from app.services.ai import AIService, AITurnResult

from .stt import Transcription, WhisperSTT
from .tts import PiperTTS, SynthesizedAudio
from .vad import FRAME_SAMPLES, SAMPLE_RATE, SileroVAD, SpeechEvent

_FRAME_BYTES = FRAME_SAMPLES * 2
_MAX_CHUNK_BYTES = SAMPLE_RATE * 2
_BANGLA_HINT_MIN_PROBABILITY = 0.5
_T = TypeVar("_T")


class VoiceBufferLimitError(ValueError):
    """An utterance exceeded the session's capture limit."""


@dataclass(frozen=True, slots=True)
class VoiceTurn:
    transcript: Transcription
    reply: AITurnResult
    audio: SynthesizedAudio
    generation: int


class VoicePipeline:
    """Own capture state and a dedicated VAD for a single conversation."""

    def __init__(
        self,
        conversation_id: int,
        *,
        vad: SileroVAD,
        stt: WhisperSTT,
        ai: AIService,
        tts: PiperTTS,
        max_utterance_seconds: int = 20,
        authorize: Callable[[], Awaitable[None]] | None = None,
        on_interrupt: Callable[[], None] | None = None,
    ) -> None:
        if type(max_utterance_seconds) is not int or max_utterance_seconds <= 0:
            raise ValueError("max_utterance_seconds must be a positive integer")
        self._conversation_id = conversation_id
        self._vad = vad
        self._stt = stt
        self._ai = ai
        self._tts = tts
        self._authorize = authorize
        self._on_interrupt = on_interrupt
        self._max_utterance_bytes = max_utterance_seconds * SAMPLE_RATE * 2
        self._generation = 0
        self._response: asyncio.Task[VoiceTurn | None] | None = None
        self._response_lock = asyncio.Lock()
        self._capture_lock = asyncio.Lock()
        self._responses: set[asyncio.Task[VoiceTurn | None]] = set()
        self._closed = False
        self._utterance = bytearray()
        self._reset_capture()

    def _reset_capture(self) -> None:
        self._pending = b""
        self._speech_start: int | None = None
        self._utterance.clear()
        self._vad.reset()

    @property
    def generation(self) -> int:
        """Playback must discard audio whose generation differs from this value."""
        return self._generation

    def interrupt(self) -> None:
        """Invalidate pending or playing audio while preserving microphone capture."""
        self._generation += 1
        response, self._response = self._response, None
        if response is not None:
            response.cancel()
        if self._on_interrupt is not None:
            self._on_interrupt()

    async def process(self, pcm: bytes) -> list[VoiceTurn]:
        """Consume up to one second of mono 16 kHz signed little-endian PCM.

        Submit chunks in arrival order on one event loop. Callers may submit
        more chunks while an earlier call awaits a response.
        Check each returned turn's generation again before sending its audio.
        """
        response = await self.feed(pcm)
        return await self.result(response) if response is not None else []

    async def feed(
        self, pcm: bytes, *, discontinuity: bool = False
    ) -> asyncio.Task[VoiceTurn | None] | None:
        """Advance capture and return pending work without waiting for inference."""
        if len(pcm) % 2 or len(pcm) > _MAX_CHUNK_BYTES:
            raise ValueError("Voice feed requires whole 16-bit samples and at most one second of PCM")
        async with self._capture_lock:
            if self._closed:
                return None
            if discontinuity:
                self.interrupt()
                self._reset_capture()
            response = None
            try:
                data = self._pending + pcm
                complete = len(data) - len(data) % _FRAME_BYTES
                for offset in range(0, complete, _FRAME_BYTES):
                    frame = data[offset : offset + _FRAME_BYTES]
                    events = await _finish_stage(asyncio.to_thread(self._vad.process, frame))
                    utterance = self._process_frame(frame, events)
                    if utterance:
                        # Only schedule the latest utterance in this capture batch.
                        response = (utterance, self._generation)
                self._pending = data[complete:]
            except (Exception, asyncio.CancelledError):
                self.interrupt()
                self._reset_capture()
                raise
            if self._closed or response is None or response[1] != self._generation:
                return None
            task = self._response = asyncio.create_task(self._reply(*response))
            self._responses.add(task)
            task.add_done_callback(self._response_done)
            return task

    def _response_done(self, task: asyncio.Task[VoiceTurn | None]) -> None:
        self._responses.discard(task)
        if not task.cancelled():
            task.exception()

    async def result(self, response: asyncio.Task[VoiceTurn | None]) -> list[VoiceTurn]:
        try:
            turn = await asyncio.shield(response)
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if caller is not None and caller.cancelling():
                if response is self._response:
                    await self._discard_current_capture()
                raise
            return []
        except Exception:
            if response is not self._response:
                return []
            await self._discard_current_capture()
            raise
        finally:
            if response is self._response and response.done():
                self._response = None

        if turn is None or turn.generation != self._generation:
            return []
        return [turn]

    async def close(self) -> None:
        self._closed = True
        await self._discard_current_capture()
        await asyncio.gather(*self._responses, return_exceptions=True)

    async def _discard_current_capture(self) -> None:
        self.interrupt()
        generation = self._generation
        async with self._capture_lock:
            if generation == self._generation:
                self._reset_capture()

    def _process_frame(self, frame: bytes, events: list[SpeechEvent]) -> bytes | None:
        if events:
            event = events[0]  # Silero emits at most one boundary per frame.
            if event.kind == "start":
                self.interrupt()
                self._speech_start = event.sample
            elif self._speech_start is not None:
                # The endpoint points back to the first silent frame.
                speech_bytes = (event.sample - self._speech_start) * 2
                utterance = bytes(memoryview(self._utterance)[:speech_bytes])
                self._utterance.clear()
                self._speech_start = None
                return utterance

        if self._speech_start is not None:
            if len(self._utterance) + len(frame) > self._max_utterance_bytes:
                raise VoiceBufferLimitError("Voice utterance exceeded the capture limit")
            self._utterance.extend(frame)
        return None

    async def _reply(self, pcm: bytes, generation: int) -> VoiceTurn | None:
        async with self._response_lock:
            if generation != self._generation:
                return None
            if self._authorize is not None:
                await self._authorize()
            transcript = await _finish_stage(self._stt.transcribe(pcm))
            text = transcript.text.strip()
            if not text:
                return None
            # Whisper can recognize Bangla speech while transcribing in another script.
            bangla_detected = (
                transcript.language == "bn"
                and transcript.language_probability >= _BANGLA_HINT_MIN_PROBABILITY
            )
            if self._authorize is not None:
                await self._authorize()
            reply = await _finish_stage(self._ai.generate_reply(
                self._conversation_id, MessageCreateBody(role="user", content=text),
                language_hint="bn" if bangla_detected else None,
            ))
            if self._authorize is not None:
                await self._authorize()
            audio = await _finish_stage(
                self._tts.synthesize(reply.response.content, language=reply.policy.language)
            )
            return VoiceTurn(transcript, reply, audio, generation)


async def _finish_stage(stage: Coroutine[Any, Any, _T]) -> _T:
    """Keep the response lock until active native work or persistence settles."""
    worker = asyncio.create_task(stage)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        await asyncio.gather(worker, return_exceptions=True)
        raise
