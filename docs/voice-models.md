# Voice model pins

Store these assets under `data/voice-models/`. The existing `data/` Git ignore rule covers the models, their configuration files, and the upstream license notices.

| Local model path | Upstream revision | SHA-256 | License and provenance |
|---|---|---|---|
| `silero/silero_vad.onnx` | [Silero VAD v6.2.3, `5cd7945676eb32225748052e2e6a0580e4686a08`](https://github.com/snakers4/silero-vad/tree/5cd7945676eb32225748052e2e6a0580e4686a08) | `1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3` | MIT. Retain `silero/LICENSE` from the same revision. |
| `whisper-base/model.bin` | [Systran/faster-whisper-base, `ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66`](https://huggingface.co/Systran/faster-whisper-base/tree/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66) | `d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9` | MIT per the pinned model card. Multilingual FP16 weights, loaded with CPU INT8. |
| `piper/en/en_US-joe-medium.onnx` | [rhasspy/piper-voices, `614fc090ceb399b07c52e6c9e4c8cc6523a44b9f`](https://huggingface.co/rhasspy/piper-voices/tree/614fc090ceb399b07c52e6c9e4c8cc6523a44b9f/en/en_US/joe/medium) | `abf4b998e34045cbd00eaf050de2de620f81ded6eb8b85a24b022a1c2b3f08d2` | The pinned card lists CC0 for the dataset and the `rdh` base. |
| `piper/bn/bn_BD-google-medium.onnx` | [rhasspy/piper-voices, `614fc090ceb399b07c52e6c9e4c8cc6523a44b9f`](https://huggingface.co/rhasspy/piper-voices/tree/614fc090ceb399b07c52e6c9e4c8cc6523a44b9f/bn/bn_BD/google/medium) | `825dd8c2315957e0287a14b9744eca1852a688bc369ae33cf8d005b28d9e4ab1` | CC BY-SA 4.0 dataset, Hi-Fi TTS (CC BY 4.0) base attribution, and the CMU Indic notice for speaker `rm`. Retain the pinned `MODEL_CARD`. |

Keep Whisper's `config.json`, `tokenizer.json`, `vocabulary.txt`, and `README.md` beside `model.bin`. Keep each Piper `.onnx.json` and `MODEL_CARD` beside its voice. Fetch these files from the same revision as their model.

The Hugging Face binaries were checked against upstream Git LFS SHA-256 values, and the accompanying files against their upstream Git blob IDs. The Silero model from the pinned commit was byte-compared with the copy inside the official v6.2.3 PyPI wheel after verifying the wheel's published SHA-256.
