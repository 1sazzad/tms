"""In-memory PCM adapters for the aiortc audio tracks."""

import asyncio
from array import array
from collections import deque
from dataclasses import dataclass
from fractions import Fraction
from sys import byteorder

from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame, AudioResampler


CAPTURE_RATE = 16_000
PLAYBACK_RATE = 48_000
PLAYBACK_FRAME_SAMPLES = 960
MAX_PLAYBACK_SECONDS = 2
_BYTES_PER_SAMPLE = 2
_PLAYBACK_FRAME_BYTES = PLAYBACK_FRAME_SAMPLES * _BYTES_PER_SAMPLE
_PLAYBACK_TIME_BASE = Fraction(1, PLAYBACK_RATE)
_PLAYBACK_INTERVAL = float(PLAYBACK_FRAME_SAMPLES * _PLAYBACK_TIME_BASE)
_PLAYBACK_CAPACITY = MAX_PLAYBACK_SECONDS * PLAYBACK_RATE * _BYTES_PER_SAMPLE


def _native_pcm(pcm: bytes) -> bytes:
    if byteorder == "little":
        return pcm
    samples = array("h")
    samples.frombytes(pcm)
    samples.byteswap()
    return samples.tobytes()


def _frame_pcm(frame: AudioFrame) -> bytes:
    size = frame.samples * _BYTES_PER_SAMPLE
    return _native_pcm(bytes(memoryview(frame.planes[0])[:size]))


def _pcm_frame(pcm: bytes, sample_rate: int) -> AudioFrame:
    frame = AudioFrame(format="s16", layout="mono", samples=len(pcm) // _BYTES_PER_SAMPLE)
    frame.sample_rate = sample_rate
    frame.planes[0].update(_native_pcm(pcm))
    return frame


def playback_pcm(pcm: bytes, sample_rate: int, *, max_seconds: int) -> bytes:
    """Convert a bounded complete clip to the playback track's sample rate."""
    if type(sample_rate) is not int or not 8_000 <= sample_rate <= 192_000:
        raise ValueError("Invalid playback sample rate")
    if len(pcm) % _BYTES_PER_SAMPLE:
        raise ValueError("Playback requires whole 16-bit samples")
    samples = len(pcm) // _BYTES_PER_SAMPLE
    if samples > sample_rate * max_seconds:
        raise BufferError("Playback clip limit reached")
    size = round(Fraction(samples * PLAYBACK_RATE, sample_rate)) * _BYTES_PER_SAMPLE
    if sample_rate == PLAYBACK_RATE or not size:
        return pcm[:size]
    resampler = AudioResampler(format="s16", layout="mono", rate=PLAYBACK_RATE)
    # Trailing silence drains the filter even for a very short clip.
    padded = pcm + bytes(128 * _BYTES_PER_SAMPLE)
    frames = resampler.resample(_pcm_frame(padded, sample_rate)) + resampler.resample(None)
    return b"".join(_frame_pcm(frame) for frame in frames)[:size]


@dataclass(frozen=True, slots=True)
class CapturedPCM:
    """Packed 16 kHz mono s16le PCM with PTS in 16 kHz sample units."""

    pcm: bytes
    pts: int


class InboundAudio:
    """Pull decoded frames and resample without creating a background capture queue."""

    def __init__(self, track: MediaStreamTrack):
        if track.kind != "audio":
            raise ValueError("An audio track is required")
        self._track = track
        self._resampler: AudioResampler | None = None
        self._format: tuple[int, str, str] | None = None
        self._source_end: Fraction | None = None
        self._next_pts: int | None = None
        self._pending: deque[CapturedPCM] = deque()
        self._reader: asyncio.Task | None = None
        self._ended = False
        self._stopped = False

    async def recv(self) -> CapturedPCM:
        if self._reader is not None:
            raise RuntimeError("Inbound audio has one consumer")
        while not self._pending:
            if self._ended or self._stopped:
                raise MediaStreamError
            self._reader = asyncio.create_task(self._track.recv())
            try:
                frame = await self._reader
            except MediaStreamError:
                self._ended = True
                self._flush()
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if self._stopped and task is not None and not task.cancelling():
                    raise MediaStreamError from None
                raise
            else:
                if self._stopped:
                    raise MediaStreamError
                self._convert(frame)
            finally:
                self._reader = None
        return self._pending.popleft()

    def _convert(self, frame: AudioFrame) -> None:
        if (
            not isinstance(frame, AudioFrame)
            or not 8_000 <= frame.sample_rate <= 192_000
            or not 0 < frame.samples <= frame.sample_rate
            or len(frame.layout.channels) not in (1, 2)
        ):
            raise ValueError("Invalid decoded audio frame")
        start = self._source_end if self._source_end is not None else Fraction(0)
        if frame.pts is not None and frame.time_base is not None:
            start = frame.pts * frame.time_base
        source_format = (frame.sample_rate, frame.format.name, frame.layout.name)
        discontinuous = self._source_end is not None and abs(
            start - self._source_end
        ) > Fraction(1, frame.sample_rate)
        if self._source_end is not None and not discontinuous:
            start = self._source_end
        if self._format != source_format or discontinuous:
            self._flush()
            self._resampler = AudioResampler(format="s16", layout="mono", rate=CAPTURE_RATE)
            self._format = source_format
            start_pts = round(start * CAPTURE_RATE)
            self._next_pts = start_pts if self._next_pts is None else max(self._next_pts, start_pts)
        self._source_end = start + Fraction(frame.samples, frame.sample_rate)
        self._append(self._resampler.resample(frame))

    def _append(self, frames: list[AudioFrame]) -> None:
        if self._next_pts is None:
            return
        for frame in frames:
            self._pending.append(CapturedPCM(_frame_pcm(frame), self._next_pts))
            self._next_pts += frame.samples

    def _flush(self) -> None:
        if self._resampler is not None:
            self._append(self._resampler.resample(None))
            self._resampler = None

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._pending.clear()
        self._resampler = None
        if self._reader is not None:
            self._reader.cancel()
        self._track.stop()


class OutboundAudioTrack(MediaStreamTrack):
    """Pace 20 ms mono frames and bound queued playback in sample units."""

    kind = "audio"

    def __init__(self, *, revoked: asyncio.Event | None = None):
        super().__init__()
        self._revoked = revoked
        self._buffer = bytearray()
        self._stopped = asyncio.Event()
        self._space = asyncio.Event()
        self._recv_lock = asyncio.Lock()
        self._deadline: float | None = None
        self._next_pts = 0

    def enqueue(self, pcm: bytes, sample_rate: int) -> None:
        """Queue one complete s16le mono clip. Overflow leaves queued audio intact."""
        if self.readyState != "live":
            raise MediaStreamError
        pcm = playback_pcm(pcm, sample_rate, max_seconds=MAX_PLAYBACK_SECONDS)
        if len(pcm) > _PLAYBACK_CAPACITY - len(self._buffer):
            raise BufferError("Playback buffer limit reached")
        self._buffer.extend(pcm)

    async def wait_for_space(self, size: int) -> None:
        if not 0 <= size <= _PLAYBACK_CAPACITY:
            raise BufferError("Playback buffer limit reached")
        while self.readyState == "live":
            if size <= _PLAYBACK_CAPACITY - len(self._buffer):
                return
            self._space.clear()
            await self._space.wait()
        raise MediaStreamError

    def clear(self) -> None:
        self._buffer.clear()
        self._space.set()

    async def recv(self) -> AudioFrame:
        async with self._recv_lock:
            if self.readyState != "live":
                raise MediaStreamError
            loop = asyncio.get_running_loop()
            now = loop.time()
            deadline = now if self._deadline is None else self._deadline
            pts = self._next_pts
            if now - deadline >= _PLAYBACK_INTERVAL:
                skipped = int((now - deadline) / _PLAYBACK_INTERVAL)
                pts += skipped * PLAYBACK_FRAME_SAMPLES
                deadline = now
            if deadline > now:
                try:
                    async with asyncio.timeout_at(deadline):
                        await self._stopped.wait()
                except TimeoutError:
                    pass
            if self.readyState != "live":
                raise MediaStreamError

            if self._revoked is not None and self._revoked.is_set():
                self.clear()
            pcm = bytes(self._buffer[:_PLAYBACK_FRAME_BYTES])
            del self._buffer[:_PLAYBACK_FRAME_BYTES]
            self._space.set()
            frame = _pcm_frame(pcm.ljust(_PLAYBACK_FRAME_BYTES, b"\x00"), PLAYBACK_RATE)
            frame.pts = pts
            frame.time_base = _PLAYBACK_TIME_BASE
            self._next_pts = pts + PLAYBACK_FRAME_SAMPLES
            self._deadline = deadline + _PLAYBACK_INTERVAL
            return frame

    def stop(self) -> None:
        self.clear()
        self._stopped.set()
        super().stop()
