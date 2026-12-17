"""Streaming Silero voice activity detection for mono 16 kHz PCM."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import onnxruntime as ort

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 512
_CONTEXT_SAMPLES = 64
_FRAME_BYTES = FRAME_SAMPLES * 2
_DEFAULT_MODEL = Path("data/voice-models/silero/silero_vad.onnx")


@dataclass(frozen=True, slots=True)
class SpeechEvent:
    """A boundary in samples relative to the last reset."""

    kind: Literal["start", "end"]
    sample: int


class SileroVAD:
    """Own one instance per audio stream and feed it sequentially."""

    def __init__(
        self,
        model_path: str | Path = _DEFAULT_MODEL,
        *,
        speech_threshold: float = 0.5,
        silence_threshold: float = 0.35,
        min_silence_ms: int = 300,
    ) -> None:
        if not 0 <= silence_threshold < speech_threshold <= 1:
            raise ValueError("Require 0 <= silence_threshold < speech_threshold <= 1")
        if type(min_silence_ms) is not int or min_silence_ms <= 0:
            raise ValueError("min_silence_ms must be a positive integer")

        self._speech_threshold = speech_threshold
        self._silence_threshold = silence_threshold
        self._min_silence_samples = min_silence_ms * SAMPLE_RATE // 1000
        self._sample_rate = np.array(SAMPLE_RATE, dtype=np.int64)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(model_path), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self.reset()

    def reset(self) -> None:
        """Discard pending PCM, model state, and all speech timing."""
        self._pending = b""
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, _CONTEXT_SAMPLES), dtype=np.float32)
        self._sample = 0
        self._speaking = False
        self._silence_start: int | None = None

    def process(self, pcm: bytes) -> list[SpeechEvent]:
        """Accept little-endian signed 16-bit PCM and emit confirmed boundaries.

        Incomplete frames are buffered across calls. An end event is emitted
        after the configured silence and points to the start of that silence.
        """
        if len(pcm) % 2:
            raise ValueError("PCM must contain whole 16-bit samples")

        audio = self._pending + pcm
        complete = len(audio) - len(audio) % _FRAME_BYTES
        events = []
        for offset in range(0, complete, _FRAME_BYTES):
            frame = np.frombuffer(audio, dtype="<i2", count=FRAME_SAMPLES, offset=offset)
            normalized = frame.astype(np.float32).reshape(1, FRAME_SAMPLES) / 32768.0
            model_input = np.concatenate((self._context, normalized), axis=1)
            probability, state = self._session.run(
                None, {"input": model_input, "state": self._state, "sr": self._sample_rate}
            )
            self._state = state
            self._context = normalized[:, -_CONTEXT_SAMPLES:]
            event = self._advance(float(probability.item()))
            if event is not None:
                events.append(event)
        self._pending = audio[complete:]
        return events

    def _advance(self, probability: float) -> SpeechEvent | None:
        frame_start = self._sample
        self._sample += FRAME_SAMPLES
        if not self._speaking:
            if probability >= self._speech_threshold:
                self._speaking = True
                return SpeechEvent("start", frame_start)
            return None

        if probability >= self._silence_threshold:
            self._silence_start = None
            return None
        if self._silence_start is None:
            self._silence_start = frame_start
        if self._sample - self._silence_start < self._min_silence_samples:
            return None

        event = SpeechEvent("end", self._silence_start)
        self._speaking = False
        self._silence_start = None
        return event
