"""Bind one authorized WebRTC audio stream to the shared voice pipeline."""

import asyncio
import logging
from collections.abc import Callable
from functools import lru_cache
from threading import Event

from aiortc.mediastreams import MediaStreamError
from sqlalchemy.orm import Session

from app.services.ai import AIService
from app.services.call import authorize_voice_turn
from app.services.exceptions import ConflictError, NotFoundError
from app.voice.media import CapturedPCM, OutboundAudioTrack, PLAYBACK_RATE, playback_pcm
from app.voice.pipeline import VoiceBufferLimitError, VoicePipeline, VoiceTurn
from app.voice.stt import WhisperSTT
from app.voice.tts import PiperTTS
from app.voice.vad import SileroVAD


_MAX_REPLY_SECONDS = 60
_PLAYBACK_CHUNK_BYTES = PLAYBACK_RATE // 4 * 2
logger = logging.getLogger(__name__)


class VoiceAccessError(ConflictError):
    """The bound customer may no longer use the voice stream."""


@lru_cache(maxsize=1)
def _speech_models() -> tuple[WhisperSTT, PiperTTS]:
    return WhisperSTT(), PiperTTS()


class VoiceMedia:
    def __init__(
        self,
        conversation_id: int,
        customer_id: int,
        session_factory: Callable[[], Session],
        revoked: asyncio.Event,
        playback: OutboundAudioTrack,
    ) -> None:
        self._conversation_id = conversation_id
        self._customer_id = customer_id
        self._sessions = session_factory
        self._revoked = revoked
        self._playback = playback
        self._stopped = Event()
        self._pipeline: VoicePipeline | None = None
        self._next_capture_pts: int | None = None
        self._output: asyncio.Task | None = None

    def authorize_db(self, db: Session, conversation_id: int) -> None:
        if self._stopped.is_set() or self._revoked.is_set() or conversation_id != self._conversation_id:
            raise VoiceAccessError("Customer voice permission is required")
        try:
            authorize_voice_turn(db, conversation_id, self._customer_id)
        except (NotFoundError, ConflictError):
            raise VoiceAccessError("Customer voice permission is required") from None

    def _authorize(self) -> None:
        with self._sessions() as db, db.begin():
            self.authorize_db(db, self._conversation_id)

    async def authorize(self) -> None:
        self._check_revoked()
        await asyncio.to_thread(self._authorize)
        self._check_revoked()

    def _check_revoked(self) -> None:
        if self._revoked.is_set() or self._stopped.is_set():
            raise VoiceAccessError("Customer voice permission is required")

    async def start(self, ai: AIService) -> None:
        await self.authorize()
        await self.prepare(ai)
        await self.authorize()

    async def prepare(self, ai: AIService) -> None:
        """Load capture resources before attaching the stream to connected media."""
        self._check_revoked()
        worker = asyncio.create_task(asyncio.to_thread(self._build_pipeline, ai))
        try:
            self._pipeline = await asyncio.shield(worker)
        except asyncio.CancelledError:
            await asyncio.gather(worker, return_exceptions=True)
            raise
        self._check_revoked()

    def _build_pipeline(self, ai: AIService) -> VoicePipeline:
        stt, tts = _speech_models()
        return VoicePipeline(
            self._conversation_id, vad=SileroVAD(), stt=stt, ai=ai, tts=tts,
            authorize=self.authorize, on_interrupt=self._interrupt_playback,
        )

    async def capture(self, chunk: CapturedPCM) -> None:
        if self._pipeline is None or self._revoked.is_set() or self._stopped.is_set():
            return
        gap = self._next_capture_pts is not None and self._next_capture_pts != chunk.pts
        self._next_capture_pts = chunk.pts + len(chunk.pcm) // 2
        try:
            response = await self._pipeline.feed(chunk.pcm, discontinuity=gap)
        except VoiceBufferLimitError:
            return
        if response is not None and not self._revoked.is_set() and not self._stopped.is_set():
            self._output = asyncio.create_task(self._play(response))

    async def _play(self, response: asyncio.Task[VoiceTurn | None]) -> None:
        pipeline = self._pipeline
        if pipeline is None:
            return
        try:
            for turn in await pipeline.result(response):
                audio = await asyncio.to_thread(
                    playback_pcm, turn.audio.pcm, turn.audio.sample_rate,
                    max_seconds=_MAX_REPLY_SECONDS,
                )
                for offset in range(0, len(audio), _PLAYBACK_CHUNK_BYTES):
                    pcm = audio[offset:offset + _PLAYBACK_CHUNK_BYTES]
                    await self._playback.wait_for_space(len(pcm))
                    await self.authorize()
                    if turn.generation != pipeline.generation:
                        return
                    self._playback.enqueue(pcm, PLAYBACK_RATE)
        except VoiceAccessError:
            if not self._stopped.is_set():
                self._revoked.set()
            self._playback.clear()
        except MediaStreamError:
            pass
        except Exception as exc:
            logger.warning("Voice response could not be played (%s)", type(exc).__name__)

    def _interrupt_playback(self) -> None:
        self._playback.clear()
        if self._output is not None and self._output is not asyncio.current_task():
            self._output.cancel()

    def stop(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()
        if self._pipeline is not None:
            self._pipeline.interrupt()

    async def close(self) -> None:
        self.stop()
        if self._output is not None:
            await asyncio.gather(self._output, return_exceptions=True)
        if self._pipeline is not None:
            await self._pipeline.close()
