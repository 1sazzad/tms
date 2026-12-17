import asyncio
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace

import pytest

pytest.importorskip("piper_tts")

from app.voice import tts


def test_selects_and_caches_voices_and_synthesizes_off_loop(tmp_path, monkeypatch):
    english = tmp_path / "en/en_US-joe-medium.onnx"
    bangla = tmp_path / "bn/bn_BD-google-medium.onnx"
    for path in (english, bangla):
        path.parent.mkdir()
        path.touch()
        path.with_suffix(".onnx.json").touch()

    loop_thread = get_ident()
    loads = []

    class Voice:
        def __init__(self, path):
            self.config = SimpleNamespace(sample_rate=22050 if path == english else 16000)

        @staticmethod
        def load(path, *, config_path, use_cuda):
            assert get_ident() != loop_thread
            assert config_path == path.with_suffix(".onnx.json")
            assert use_cuda is False
            loads.append(path)
            return Voice(path)

        def synthesize(self, text):
            assert get_ident() != loop_thread
            expected_text = "Hello" if self.config.sample_rate == 22050 else "হ্যালো"
            assert text == expected_text
            yield SimpleNamespace(audio_int16_bytes=b"\x01\x00")
            yield SimpleNamespace(audio_int16_bytes=b"\xff\xff")

    monkeypatch.setattr(tts, "PiperVoice", Voice)

    async def run():
        service = tts.PiperTTS(tmp_path)
        for language, text, rate in (
            ("en", " Hello ", 22050), ("bn", "হ্যালো", 16000), ("en", "Hello", 22050)
        ):
            assert await service.synthesize(text, language=language) == tts.SynthesizedAudio(
                b"\x01\x00\xff\xff", rate
            )

    asyncio.run(run())
    assert loads == [english, bangla]


@pytest.mark.parametrize(("text", "language", "error"), [
    ("Hello", "fr", "language"),
    (" \n ", "en", "non-empty text"),
])
def test_rejects_invalid_input(text, language, error):
    with pytest.raises(ValueError, match=error):
        asyncio.run(tts.PiperTTS().synthesize(text, language=language))


def test_missing_local_voice_config_fails_before_loading(tmp_path, monkeypatch):
    model = tmp_path / "en/en_US-joe-medium.onnx"
    model.parent.mkdir()
    model.touch()
    monkeypatch.setattr(tts.PiperVoice, "load", lambda *a, **kw: pytest.fail("Voice should not load"))

    with pytest.raises(FileNotFoundError, match=r"en_US-joe-medium\.onnx\.json"):
        asyncio.run(tts.PiperTTS(tmp_path).synthesize("Hello", language="en"))


@pytest.mark.parametrize(("language", "text", "model"), [
    ("en", "Hello, how can I help?", "en/en_US-joe-medium.onnx"),
    ("bn", "হ্যালো, আপনাকে কীভাবে সাহায্য করতে পারি?", "bn/bn_BD-google-medium.onnx"),
])
def test_synthesizes_pcm_with_pinned_local_voice(language, text, model):
    voice_dir = Path("data/voice-models/piper")
    if not (voice_dir / model).is_file():
        pytest.skip("Pinned local Piper voice is unavailable")

    result = asyncio.run(tts.PiperTTS(voice_dir).synthesize(text, language=language))

    assert result.sample_rate == 22050
    assert len(result.pcm) % 2 == 0
    assert len(result.pcm) > result.sample_rate // 2
    assert any(result.pcm)
