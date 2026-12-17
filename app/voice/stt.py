"""Offline transcription of mono 16 kHz PCM utterances."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import numpy as np
from faster_whisper import WhisperModel

_DEFAULT_MODEL = Path("data/voice-models/whisper-base")
_MODEL_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")


@dataclass(frozen=True, slots=True)
class Transcription:
    text: str
    language: str
    language_probability: float


class WhisperSTT:
    """Load the multilingual model lazily and serialize CPU inference."""

    def __init__(self, model_path: str | Path = _DEFAULT_MODEL) -> None:
        self._model_path = Path(model_path).resolve()
        self._model: WhisperModel | None = None
        self._inference_lock = Lock()

    async def transcribe(self, pcm: bytes) -> Transcription:
        """Transcribe signed 16-bit little-endian PCM and autodetect its language."""
        if not pcm or len(pcm) % 2:
            raise ValueError("PCM must contain one or more whole 16-bit samples")
        return await asyncio.to_thread(self._transcribe, pcm)

    def _transcribe(self, pcm: bytes) -> Transcription:
        with self._inference_lock:
            if self._model is None:
                for filename in _MODEL_FILES:
                    path = self._model_path / filename
                    if not path.is_file():
                        raise FileNotFoundError(f"Missing local Whisper model file: {path}")
                self._model = WhisperModel(
                    str(self._model_path),
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=2,
                    local_files_only=True,
                )

            audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
            segments, info = self._model.transcribe(
                audio,
                language=None,
                task="transcribe",
                beam_size=1,
                temperature=0.0,
                without_timestamps=True,
                condition_on_previous_text=False,
            )
            # Decoding happens while consuming the iterator.
            text = " ".join(part for segment in segments if (part := segment.text.strip()))
            return Transcription(text, info.language, info.language_probability)
