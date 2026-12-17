# Phase 10 — Local voice pipeline

Phase 10 adds a Python pipeline for a single conversation on Windows x64 and Python 3.11. The integration boundary is [`VoicePipeline.process`](../app/voice/pipeline.py). The application currently exposes call metadata through REST. Customer-facing signaling, media and playback are pending.

## Architecture and behavior

1. A caller supplies ordered mono 16 kHz signed 16-bit little-endian PCM on one event loop. The pipeline admits at most one second of PCM per feed and defaults to a 20-second capture limit, including buffered endpoint silence. Silero uses 512-sample frames, recurrent state, and configurable speech and silence thresholds. It confirms the endpoint after sustained silence and returns the timestamp of the first silent frame so the pipeline can trim it before STT.
2. The pinned multilingual Whisper Base model loads locally with CPU INT8 and two inference threads. A worker thread runs language detection and single-pass greedy decoding with timestamps disabled. Empty transcripts produce no messages or audio. Bangla script or a Bangla detection score of at least 0.5 selects Bangla reply localization. Intent classification and stored user text use the transcript as received, after trimming surrounding whitespace.
3. [`AIService.generate_reply`](../app/services/ai.py) persists the user and assistant messages against the caller-supplied conversation ID. Phase 09 policy approval and provider controls apply. Only recognized greetings reach a provider, using fixed prompts. The voice language hint affects reply localization, while intent recognition continues to use the original text. Supported policy answers use verified facts. Unresolved requests receive a deterministic reply.
4. Piper lazily loads the explicitly selected English or Bangla voice and synthesizes off the event loop. It returns complete mono signed 16-bit PCM with native sample-rate metadata. Both pinned voices run at 22,050 Hz. [`requirements-voice.txt`](../requirements-voice.txt) supplies the optional voice dependencies, and [voice model pins](voice-models.md) records provenance, checksums and licensing. Model files are stored under the existing Git-ignored `data/` directory.
5. New speech increments the playback generation and cancels the prior response task without clearing the new utterance. An already-started stage finishes under the per-session response lock before a later turn enters inference. Saved messages follow `AIService` transaction semantics. The playback caller must check the generation before sending or playing audio. Capture recovers after processing errors or cancellation of the active feed.

## Benchmark results

Measurements used an Intel Core i3-1005G1, 8 GB RAM, no GPU, and locally synthesized PCM samples. Cold measurements began with unloaded Python speech models. Warm measurements reused those models. Readiness is the VAD-estimated end of speech to complete PCM availability, including 320 ms of endpoint confirmation. Browser playback, network latency and any WebRTC resampling are outside that measurement. Peak RAM below is the Python process working set and excludes Ollama.

| Initial path | Cold / warm PCM ready | Cold / warm Whisper | Cold / warm AI and persistence | Cold / warm Piper | Peak Python RAM |
|---|---:|---:|---:|---:|---:|
| English deterministic | 3.93 / 2.42–2.52 s | 2.60 / 1.78–1.85 s | 45 / 38–39 ms | 0.97 / 0.28–0.31 s | 559 MiB |
| Bangla input, deterministic, two samples | 4.00–7.73 / 2.94–9.36 s | 2.51–6.24 / 2.17–8.58 s | 31–46 / 23–40 ms | 1.12–1.14 / 0.40–0.54 s | 661 MiB |
| English greeting, Ollama `qwen2.5:1.5b` | 7.85 / 5.36–5.86 s | 2.39 / 1.96–2.33 s | 4.23 / 2.93–3.27 s | 0.92 / 0.13–0.26 s | 481 MiB |
| Bangla greeting, deterministic fallback | 3.81 / 2.45–2.69 s | 2.31 / 1.73–1.95 s | 44 / 36–39 ms | 1.13 / 0.37–0.38 s | 564 MiB |

The initial benchmark missed the two-second target on all 19 runs. Silero used 11–43 ms of CPU time per sample. Whisper dominated deterministic turns. Ollama took 4.18 s on the first provider call and 2.87–3.15 s on later calls. System-wide available RAM reached a low of 3,075 MiB during the Ollama runs. The Bangla greeting did not reach Ollama because Whisper classified it as Turkish. Gemini timing is unavailable because cloud inference was disabled.

After the decoding and Bangla routing changes, one warm English sample took **7.18 s** to produce PCM (**5.96 s STT**), and one warm Bangla sample took **7.55 s** (**5.83 s STT**). The Bangla sample selected Bangla TTS, but its transcript was still inaccurate. These single follow-up measurements did not establish a latency improvement. English was slower than in the initial runs, and both missed the target.

## Review findings and unmet requirements

| Requirement | Evidence or remaining gap |
|---|---|
| FR-02–04, AC-02–04 | The local pipeline produces reply PCM. Incoming and authorized outgoing calls still need authenticated signaling, invitation and acceptance, encrypted media, WebRTC audio conversion, and verified client playback. |
| FR-11, AC-07 | Chat and voice reuse `AIService` and its conversation history persistence. Cross-channel identity, authorization, and session binding still need an application entry point. `VoicePipeline` trusts the supplied conversation ID, and `AIService` checks active-conversation status rather than voice channel ownership. |
| FR-12, AC-08 | Both Piper voices synthesize successfully. Bangla recognition can emit non-Bangla script or misidentify short utterances. Reply localization alone cannot recover lost intent. Bilingual quality on real speakers remains unverified. |
| FR-17, AC-05 | Integration tests cover interruption during STT, AI persistence, and TTS. The media adapter must check generations while transmitting audio and stop or flush queued playback. An already-running stage can delay the next response until it settles. |
| FR-18, AC-09–10, NFR-05–06 | The pipeline holds raw PCM in memory and uses the shared persistence path for transcripts and replies. A future media boundary must enforce conversation ownership, consent and opt-outs before capture or dispatch, plus transcript retention and access controls. Disconnect handling must discard capture state as well as invalidating playback. |
| NFR-02–04 | The two-second audible-start target is unmet even at PCM readiness. Production concurrency and availability remain unmeasured. |

Phase 09 continues to control the authority of business answers. Test coverage includes in-memory audio handling, real SQLite persistence, stale response suppression, and local speech model smoke tests. Internet media and client playback require separate validation.

## Verification

The full suite ran once via RTK with the voice dependencies and local models available and Hugging Face offline mode enabled. All **574 tests passed** in 114.44 seconds. `pip check` found no broken requirements. The four local model binaries matched their documented SHA-256 pins and remained Git-ignored.
