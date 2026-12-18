# Phase 11 — Browser voice calling

Phase 11 connects browser WebRTC calls to the [Phase 10 voice pipeline](phase-10.md). The implementation supports one active call in a single worker. The [SRS](srs.md) defines acceptance criteria, and the [SAD](sad.md) documents the signaling contract.

## Architecture and engineering decisions

- [The browser client](../app/browser/client.mjs) handles customer-initiated calls and operator invitations. Both participants must be online for an invitation. The recipient can accept or reject it, and either participant can hang up. The customer browser handles the microphone and speaker. The operator browser handles signaling.
- [The signaling hub](../app/api/signaling.py) checks conversation ownership and allows one signaling socket per account, up to 16 sockets. It validates messages up to 64 KiB, limits each call to 64 customer ICE candidates, and gives setup 30 seconds. The customer sends the SDP offer after acceptance and can trickle ICE candidates. The aiortc peer returns its answer with gathered candidates.
- A call reaches `connected` after recipient acceptance, a live DTLS connection, and voice setup. REST status updates cannot connect a call. Hangup, rejection, timeout, revocation, and failure share a finalizer. The first terminal outcome and end time are written to the call and conversation in one SQLite transaction. The finalizer stops audio, closes the peer, cancels pending inference, and waits for in-flight native work to settle before releasing the call slot.
- [PyAV adapters](../app/voice/media.py) convert inbound audio to timestamped 16 kHz mono signed 16-bit PCM and send paced 20 ms frames at 48 kHz. Playback queues up to two seconds. Silero detects utterances, Whisper transcribes them, the shared AI service handles policy and persistence, and Piper synthesizes replies. Native inference runs off the event loop. Reply stages run serially, and barge-in discards stale queued audio.

## Security and privacy

- REST uses bearer tokens whose SHA-256 digests map to an operator or customer account. The browser exchanges its bearer token for an origin-bound, single-use signaling ticket that expires after 30 seconds. Token and ticket handling use in-memory state. Production browser access requires same-origin HTTPS and WSS through the loopback-bound application.
- Customer access is scoped to the owning conversation, including transcript reads. Only operators can initiate outbound calls. Calls require stored voice consent and a cleared opt-out flag. The server checks permission before outbound dispatch, media activation, inference, transcript and reply writes, and playback. Revocation terminates the active call and stops queued audio.
- WebRTC negotiates one encrypted audio section using DTLS-SRTP. Private ICE destinations are disabled by default. Enable `WEBRTC_ALLOW_PRIVATE_ICE` only for trusted local validation. Keep raw audio recording disabled. API responses use `Cache-Control: no-store`, and application logging redacts credential-bearing handshake details.
- Voice transcripts and replies expire from API reads and inference history after 30 days by default. Configure the period with `VOICE_TRANSCRIPT_RETENTION_DAYS`. A worker deletes expired database rows every 15 minutes while the application is running. Backups and archived database files require a separate retention policy.

## Dependencies and setup

The backend uses FastAPI 0.168.1, Uvicorn 0.58.0 with wsproto 1.2.0, SQLAlchemy 2.1.10, and Alembic 1.20.1. The optional voice requirements pin aiortc 1.17.2 and PyAV 16.1.0. Local speech processing uses Silero through ONNX Runtime, faster-whisper with CTranslate2, and Piper. See the [voice requirements](../requirements-voice.txt) and [model pins](voice-models.md).

Alembic revision `e7f4ad219c80` adds persistent consent and opt-out fields. Existing customers start without consent. Use `ICE_SERVERS` to configure up to one STUN and one TURN server. See the [browser setup and manual validation instructions](browser-voice.md).

## Test results

| Check | Recorded result |
|---|---|
| Full Python suite, final RTK run | 616 passed, 0 failed |
| JavaScript browser controller suite | 4 passed, 0 failed |
| Python dependency consistency | `pip check` passed |
| Alembic | A disposable SQLite database upgraded to `e7f4ad219c80`. `alembic check` detected no new upgrade operations. |
| Git diff checks | Staged, unstaged, and untracked-file whitespace checks passed. |

Automated coverage includes a real loopback DTLS audio connection with mocked speech inference, ownership and consent enforcement, transcript expiry and deletion, lifecycle races, and browser controller tests with mocked browser APIs. The final Python run followed fixes to the evaluation authentication and voice consent fixtures. Phase 11 ran no benchmarks.

## Unresolved acceptance criteria

| Requirement | Remaining validation |
|---|---|
| AC-02, AC-03, AC-04 | Validate incoming and outbound calls between real browser devices over the internet, including microphone permissions, speaker playback, and direct and TURN-relayed connections. |
| AC-05 | Verify audible barge-in with real speech and browser playback. Automated tests cover stale-audio disposal and cancellation locally. |
| AC-07 | Verify a customer workflow that uses shared chat and voice context across entry points. The implementation reuses the authenticated identity and AI persistence service. |
| AC-08 | Validate English and Bangla recognition and intelligibility with real speakers. Phase 10 recorded Bangla recognition errors. |
| AC-09, AC-10, NFR-05, NFR-06 | Verify the deployed HTTPS and WSS boundary, ownership and revocation behavior on real browser sessions, and retention for backups and archives. Local tests cover application enforcement. |
| AC-12 | Confirm that the chosen internet deployment and any TURN relay satisfy the zero-cost development requirement. |
| NFR-02 | Measure the time from end of speech to audible playback on a real browser. The two-second target remains unmet in the Phase 10 measurements, which ended at PCM readiness. |
| NFR-03, NFR-04 | Validate five simultaneous production conversations and 99% monthly availability. The current one-worker limit supports the single-call MVP scope in AC-11. |
