import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("onnxruntime")

from app.voice import vad


FRAME = bytes(vad.FRAME_SAMPLES * 2)


@pytest.fixture
def make_vad(monkeypatch):
    def make(probabilities, **settings):
        scores = iter(probabilities)
        inputs = []

        class Session:
            def run(self, outputs, feed):
                inputs.append(feed)
                return np.array([[next(scores)]]), feed["state"] + 1

        monkeypatch.setattr(vad.ort, "InferenceSession", lambda *args, **kwargs: Session())
        return vad.SileroVAD(**settings), inputs

    return make


def test_buffers_pcm_and_carries_model_context_and_state(make_vad):
    detector, inputs = make_vad([0.8, 0.8])
    frame = b"\x00\x80" * vad.FRAME_SAMPLES

    assert detector.process(frame[:200]) == []
    assert inputs == []
    assert detector.process(frame[200:] + FRAME) == [vad.SpeechEvent("start", 0)]
    np.testing.assert_array_equal(inputs[0]["input"][0, :64], np.zeros(64))
    np.testing.assert_array_equal(inputs[0]["input"][0, 64:], -np.ones(512))
    np.testing.assert_array_equal(inputs[1]["input"][0, :64], -np.ones(64))
    assert np.all(inputs[1]["state"] == 1)
    assert inputs[1]["sr"].item() == 16_000


def test_endpoint_requires_consecutive_silence_and_can_start_again(make_vad):
    detector, _ = make_vad(
        [0.6, 0.8, 0.1, 0.4, 0.1, 0.1, 0.8],
        speech_threshold=0.7,
        silence_threshold=0.3,
        min_silence_ms=64,
    )
    assert detector.process(FRAME * 5) == [vad.SpeechEvent("start", 512)]
    assert detector.process(FRAME * 2) == [
        vad.SpeechEvent("end", 2048),
        vad.SpeechEvent("start", 3072),
    ]


def test_reset_clears_model_context_pending_pcm_and_endpoint_state(make_vad):
    detector, inputs = make_vad([0.9, 0.1, 0.9], min_silence_ms=64)
    detector.process(b"\xff\x7f" * 1024 + FRAME[:4])
    detector.reset()

    assert detector.process(FRAME[:-4]) == []
    assert len(inputs) == 2
    assert detector.process(FRAME[-4:]) == [vad.SpeechEvent("start", 0)]
    assert not inputs[2]["input"].any()
    assert not inputs[2]["state"].any()


def test_rejects_partial_samples_and_invalid_settings(make_vad):
    detector, inputs = make_vad([])
    with pytest.raises(ValueError, match="whole 16-bit samples"):
        detector.process(b"\x00")
    assert inputs == []
    with pytest.raises(ValueError, match="silence_threshold"):
        make_vad([], speech_threshold=0.3, silence_threshold=0.4)
    with pytest.raises(ValueError, match="min_silence_ms"):
        make_vad([], min_silence_ms=0)
