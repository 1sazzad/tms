import asyncio
import struct
from fractions import Fraction

import pytest


pytest.importorskip("aiortc")
pytest.importorskip("av")
from aiortc import MediaStreamTrack
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame

from app.voice.media import InboundAudio, OutboundAudioTrack


class FrameSource(MediaStreamTrack):
    kind = "audio"

    def __init__(self, frames):
        super().__init__()
        self.frames = iter(frames)

    async def recv(self):
        frame = next(self.frames, None)
        if frame is None:
            raise MediaStreamError
        return frame


def stereo_frame(pts):
    frame = AudioFrame(format="s16", layout="stereo", samples=960)
    frame.sample_rate = 48_000
    frame.time_base = Fraction(1, 48_000)
    frame.pts = pts
    frame.planes[0].update(struct.pack("<hh", 3000, 9000) * 960)
    return frame


def test_capture_resamples_downmixes_flushes_and_preserves_timestamp_gaps():
    async def exercise():
        frames = [stereo_frame(48_000), stereo_frame(None), stereo_frame(52_800)]
        capture = InboundAudio(FrameSource(frames))
        chunks = []
        try:
            while True:
                chunks.append(await capture.recv())
        except MediaStreamError:
            pass
        finally:
            capture.stop()

        assert chunks[0].pts == 16_000
        first_span = [chunk for chunk in chunks if chunk.pts < 17_600]
        second_span = [chunk for chunk in chunks if chunk.pts >= 17_600]
        assert second_span[0].pts == 17_600
        for span, samples in ((first_span, 640), (second_span, 320)):
            for left, right in zip(span, span[1:]):
                assert left.pts + len(left.pcm) // 2 == right.pts
            pcm = b"".join(chunk.pcm for chunk in span)
            assert len(pcm) == samples * 2
            assert 5_900 < struct.unpack_from("<h", pcm, 100)[0] < 6_100

    asyncio.run(exercise())


def test_capture_cancellation_releases_reader_and_stop_wakes_pending_capture():
    class WaitingSource(MediaStreamTrack):
        kind = "audio"

        def __init__(self):
            super().__init__()
            self.entered = asyncio.Event()
            self.cancelled = 0

        async def recv(self):
            self.entered.set()
            try:
                await asyncio.Future()
            finally:
                self.cancelled += 1

    async def exercise():
        source = WaitingSource()
        capture = InboundAudio(source)
        reading = asyncio.create_task(capture.recv())
        await source.entered.wait()
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert source.readyState == "live"
        source.entered.clear()

        reading = asyncio.create_task(capture.recv())
        await source.entered.wait()
        capture.stop()
        capture.stop()
        with pytest.raises(MediaStreamError):
            await reading
        assert source.cancelled == 2
        assert source.readyState == "ended"
        with pytest.raises(MediaStreamError):
            await capture.recv()

    asyncio.run(exercise())


def frame_bytes(frame):
    return bytes(frame.planes[0])[:frame.samples * 2]


def test_playback_resamples_paces_frames_and_pads_underrun_with_silence():
    async def exercise():
        playback = OutboundAudioTrack()
        playback.enqueue(struct.pack("<h", 6000) * 441, 22_050)
        try:
            first = await playback.recv()
            assert (first.pts, first.time_base, first.sample_rate, first.samples) == (
                0, Fraction(1, 48_000), 48_000, 960
            )
            assert first.format.name == "s16"
            assert first.layout.name == "mono"
            assert 5_900 < struct.unpack_from("<h", frame_bytes(first), 200)[0] < 6_100

            loop = asyncio.get_running_loop()
            start = loop.time()
            second = await playback.recv()
            assert loop.time() - start >= 0.010
            assert second.pts == 960
            assert frame_bytes(second) == bytes(1920)

            await asyncio.sleep(0.060)
            resumed = await playback.recv()
            assert resumed.pts > second.pts + 960
            assert resumed.pts % 960 == 0
        finally:
            playback.stop()

    asyncio.run(exercise())


def test_playback_bounds_buffer_and_preserves_queued_audio_on_cancel():
    async def exercise():
        playback = OutboundAudioTrack()
        pcm = struct.pack("<h", 1234) * 48_000
        playback.enqueue(pcm, 48_000)
        playback.enqueue(pcm, 48_000)
        with pytest.raises(BufferError):
            playback.enqueue(b"\x01\x00", 48_000)
        with pytest.raises(ValueError):
            playback.enqueue(b"\x01", 48_000)
        assert frame_bytes(await playback.recv()) == pcm[:1920]

        reading = asyncio.create_task(playback.recv())
        await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert frame_bytes(await playback.recv()) == pcm[:1920]
        playback.clear()
        reading = asyncio.create_task(playback.recv())
        await asyncio.sleep(0)
        playback.stop()
        playback.stop()
        with pytest.raises(MediaStreamError):
            await reading
        with pytest.raises(MediaStreamError):
            playback.enqueue(pcm, 48_000)

    asyncio.run(exercise())


@pytest.mark.parametrize("rate", [8_000, 22_050, 44_100, 192_000])
def test_short_playback_clips_keep_their_sample_duration(rate):
    async def exercise():
        playback = OutboundAudioTrack()
        try:
            playback.enqueue(struct.pack("<h", 20_000) * 8, rate)
            playback.enqueue(struct.pack("<h", -5000) * 960, 48_000)
            pcm = frame_bytes(await playback.recv())
            samples = round(Fraction(8 * 48_000, rate))
            assert struct.unpack_from("<h", pcm, samples * 2)[0] == -5000
            assert struct.unpack_from("<h", pcm, (samples - 1) * 2)[0] != -5000
        finally:
            playback.stop()

    asyncio.run(exercise())
