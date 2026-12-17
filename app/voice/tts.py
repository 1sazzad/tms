"""Offline English and Bangla speech synthesis with Piper."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Literal

from piper_tts import PiperVoice

Language = Literal["en", "bn"]
_DEFAULT_VOICE_DIR = Path("data/voice-models/piper")
_VOICE_PATHS = {
    "en": "en/en_US-joe-medium.onnx",
    "bn": "bn/bn_BD-google-medium.onnx",
}


@dataclass(frozen=True, slots=True)
class SynthesizedAudio:
    """Mono signed 16-bit little-endian PCM at the voice's native sample rate."""

    pcm: bytes
    sample_rate: int


class PiperTTS:
    """Load each local voice on first use and serialize CPU synthesis."""

    def __init__(self, voice_dir: str | Path = _DEFAULT_VOICE_DIR) -> None:
        self._voice_dir = Path(voice_dir).resolve()
        self._voices: dict[Language, PiperVoice] = {}
        self._synthesis_lock = Lock()

    async def synthesize(self, text: str, *, language: Language) -> SynthesizedAudio:
        """Synthesize text using the explicitly selected English or Bangla voice."""
        if language not in _VOICE_PATHS:
            raise ValueError("Piper language must be 'en' or 'bn'")
        text = text.strip()
        if not text:
            raise ValueError("Synthesis requires non-empty text")
        return await asyncio.to_thread(self._synthesize, text, language)

    def _synthesize(self, text: str, language: Language) -> SynthesizedAudio:
        with self._synthesis_lock:
            voice = self._voices.get(language)
            if voice is None:
                model_path = self._voice_dir / _VOICE_PATHS[language]
                config_path = model_path.with_suffix(".onnx.json")
                for path in (model_path, config_path):
                    if not path.is_file():
                        raise FileNotFoundError(f"Missing local Piper voice file: {path}")
                voice = PiperVoice.load(model_path, config_path=config_path, use_cuda=False)
                self._voices[language] = voice

            pcm = b"".join(chunk.audio_int16_bytes for chunk in voice.synthesize(text))
            return SynthesizedAudio(pcm, voice.config.sample_rate)
