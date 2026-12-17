import asyncio
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("faster_whisper")

from app.voice import stt


def test_transcribes_pcm_off_loop_and_reuses_local_cpu_model(tmp_path, monkeypatch):
    for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
        (tmp_path / name).touch()
    event_loop_thread = get_ident()
    languages = iter(("en", "bn"))
    loads = []

    class Model:
        def __init__(self, path, **kwargs):
            assert get_ident() != event_loop_thread
            assert Path(path) == tmp_path.resolve()
            assert kwargs == {
                "device": "cpu", "compute_type": "int8", "cpu_threads": 2,
                "local_files_only": True,
            }
            loads.append(path)

        def transcribe(self, audio, **options):
            assert get_ident() != event_loop_thread
            assert options == {
                "language": None, "task": "transcribe", "beam_size": 1,
                "temperature": 0.0, "without_timestamps": True,
                "condition_on_previous_text": False,
            }
            assert audio.dtype == np.float32
            np.testing.assert_array_equal(audio, [-1.0, 0.5])

            def segments():
                assert get_ident() != event_loop_thread
                for text in (" one ", " ", "two "):
                    yield SimpleNamespace(text=text)

            return segments(), SimpleNamespace(language=next(languages), language_probability=0.9)

    monkeypatch.setattr(stt, "WhisperModel", Model)

    async def run():
        service = stt.WhisperSTT(tmp_path)
        for language in ("en", "bn"):
            result = await service.transcribe(b"\x00\x80\x00\x40")
            assert result == stt.Transcription("one two", language, 0.9)

    asyncio.run(run())
    assert len(loads) == 1


@pytest.mark.parametrize("pcm", [b"", b"\x00"])
def test_rejects_empty_or_partial_pcm(pcm):
    with pytest.raises(ValueError, match="whole 16-bit samples"):
        asyncio.run(stt.WhisperSTT().transcribe(pcm))


def test_missing_local_files_fail_before_model_loading(tmp_path, monkeypatch):
    monkeypatch.setattr(stt, "WhisperModel", lambda *a, **kw: pytest.fail("Model should not load"))
    with pytest.raises(FileNotFoundError, match="model.bin"):
        asyncio.run(stt.WhisperSTT(tmp_path).transcribe(b"\x00\x00"))


@pytest.fixture(scope="module")
def local_stt():
    path = Path("data/voice-models/whisper-base")
    if not (path / "model.bin").is_file():
        pytest.skip("Pinned local Whisper model is unavailable")
    return stt.WhisperSTT(path)


@pytest.mark.parametrize(
    ("language", "voice_path", "sentence", "expected_words"),
    [
        (
            "en", "en/en_US-joe-medium",
            "The weather is beautiful today. The sun is shining and the sky is blue.",
            ("weather",),
        ),
        (
            "bn", "bn/bn_BD-google-medium",
            "আমি বাংলা ভাষায় কথা বলি। বাংলাদেশ একটি সুন্দর দেশ। আজ আকাশ পরিষ্কার।",
            ("সুন্দর", "shundar", "sundar"),
        ),
    ],
)
def test_bilingual_local_smoke(local_stt, language, voice_path, sentence, expected_words):
    piper = pytest.importorskip("piper_tts")
    path = Path(f"data/voice-models/piper/{voice_path}.onnx")
    if not path.is_file():
        pytest.skip("Pinned local Piper voice is unavailable")
    voice = piper.PiperVoice.load(path, use_cuda=False)
    config = piper.SynthesisConfig(noise_scale=0.0, noise_w_scale=0.0)
    chunks = list(voice.synthesize(sentence, config))
    samples = np.concatenate([chunk.audio_float_array for chunk in chunks])
    positions = np.arange(len(samples) * 16_000 // chunks[0].sample_rate)
    positions = positions * (chunks[0].sample_rate / 16_000)
    resampled = np.interp(positions, np.arange(len(samples)), samples)
    pcm = (np.clip(resampled, -1, 32767 / 32768) * 32768).astype("<i2").tobytes()

    result = asyncio.run(local_stt.transcribe(pcm))

    assert result.language == language, result
    # Whisper Base can spell Bangla words in Latin script.
    assert any(word in result.text.casefold() for word in expected_words), result
