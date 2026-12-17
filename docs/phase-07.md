# Phase 07 — AI Inference and Conversation Integration

## 1. Objective and Scope

Add a provider-independent text inference layer and connect it to persisted conversation history. This phase delivers Gemini and Ollama adapters, controlled fallback, and a channel-independent AI turn service for local development. It builds on the existing Phase 06 REST API and SQLite schema. Public AI endpoints, live voice transport, knowledge retrieval, and business tool execution remain deferred.

## 2. Implemented Components

| Component | Responsibility |
|---|---|
| `app/ai/types.py`, `app/ai/providers/__init__.py`, `app/ai/exceptions.py` | Async `LLMProvider` protocol, immutable provider-neutral messages, requests and responses, and typed inference failures |
| Gemini adapter | GenerateContent REST calls with the API key in a header, separate system instructions, and user and model role mapping |
| Ollama adapter | Non-streaming `/api/chat` on a verified loopback runtime with context and generation limits and model unload requested after inference |
| `AIOrchestrator` | Provider selection, one eligible fallback, a shared deadline, context admission, provider metadata, and sanitized operational logs |
| `AIService` | Ordered conversation history, trusted system instructions, and separate transactions for user and assistant writes |

Cloud inference is disabled by default. When enabled, Gemini is primary and Ollama is attempted at most once after a provider timeout, unavailability, or rate limit. Authentication, configuration, invalid responses, safety blocks, and cancellation are terminal. With cloud inference disabled, the orchestrator selects Ollama directly. The total inference deadline defaults to 90 seconds and covers both attempts. HTTP redirects and automatic retries are disabled.

The orchestrator estimates context from UTF-8 bytes, request and message overhead, and reserved output tokens. It reserves the larger provider output cap when fallback is possible. The estimate is conservative for ordinary text, but tokenizers and chat templates can differ. Oversized requests are rejected intact. Process-wide guards reject overlapping inference and AI turns. Conversation lifecycle admission and multi-worker coordination remain separate work.

The AI service saves the validated user message before inference and reads bounded history in creation-time and ID order. Stored system messages are excluded. Stored user and assistant text remains untrusted context. Application-controlled instructions guide Bangla and English replies, require acknowledgment of uncertainty, and prohibit invented business information and claims that business actions were completed. Separate synchronous SQLAlchemy sessions run in worker threads and close before inference. The assistant write rechecks active state and the history snapshot in its own transaction. Failed or cancelled inference leaves the user message saved.

## 3. Security Review and Remediation

| Remediation | Resolution |
|---|---|
| R1 — Ollama cloud forwarding | Before sending conversation text, require `/api/status` to return `cloud.disabled=true` with source `env` or `both`. Start Ollama with `OLLAMA_NO_CLOUD=1` in the server process environment. Inspect `/api/show` for the configured model and reject remote backing, including remote aliases with ordinary names. Missing or ambiguous verification fails closed. |
| R1.1 — Connection-bound verification | Use one non-pooled HTTPcore HTTP/1.1 connection for status, model metadata, and chat. Connection loss prevents prompt dispatch on a replacement connection. Real loopback regression tests cover connection loss, replacement-listener isolation, and cleanup. |
| R2 — HTTP response handling | Stream success and error bodies, including verification responses, under a 1 MiB decoded-body ceiling. Bound gzip and deflate expansion before JSON parsing. Oversized bodies, malformed or unsupported encodings, and protocol violations surface as terminal errors. |
| R3 — Atomic user-message persistence | Acquire SQLite `BEGIN IMMEDIATE` before reading conversation state and inserting the AI user message in the same service-owned transaction. Deterministic tests use separate SQLite connections to exercise competing termination and verify rollback. Assistant persistence uses the same write reservation for its state and history checks. |

Phase 06 restrictions remain in force. Use synthetic development data and loopback access only. External exposure through public bindings, tunnels, or reverse proxies remains prohibited. Gemini credentials use `SecretStr` and are excluded from settings representations and dumps. Logs use provider names, latency and failure categories without conversation content or credentials. Ollama verification relies on a trusted, directly bound runtime that reports and enforces its cloud policy and keeps the connection open.

## 4. SRS Traceability

The identifiers below follow [SRS v1.0](srs.md). Verified entries describe the evidence within Phase 07's local-development scope. Partial entries identify the outstanding portion of each requirement.

| Requirement | Status | Evidence or remaining work |
|---|---|---|
| FR-01 | Partial | Provider smoke tests and AI turn integration tests passed. User-facing AI chat and its end-to-end acceptance test are deferred. |
| FR-11 | Partial | The same history and AI turn service supports chat and voice conversation records in tests. Shared context across live channels remains unverified. |
| FR-12, NFR-14 | Partial | Both providers returned short English and Bangla text. Natural conversation, accessibility, sustained bilingual quality and speech remain unverified. |
| FR-14 | Partial | AI turns persist user and assistant messages and sanitize operational logs. Secure access, retention and deletion remain outstanding. |
| NFR-01 | Unverified | The chat response-start target is 3 seconds. Adapter timings measure completed provider responses. Local adapter smoke runs each exceeded 8 seconds. |
| NFR-02, NFR-03, NFR-04, NFR-07 | Deferred | Voice latency, five simultaneous production conversations, production uptime and scalability require later validation. |
| NFR-05, NFR-06, NFR-17 | Partial | Reviewed credential, transport, loopback, verification and logging controls reduce local risk. Authentication, authorization, encrypted customer channels, consent, privacy and broader AI safety validation remain outstanding. |
| NFR-08, NFR-11, NFR-13 | Verified for Phase 07 | Modular provider interfaces, independently tested components and injected providers support maintainability, testability and portability. |
| NFR-09, NFR-12 | Partial | Typed failures, deadlines, controlled fallback and sanitized latency and failure diagnostics are tested. Broader reliability and production monitoring remain pending. |
| NFR-10 | Partial | Uncertainty and non-fabrication instructions are in place. Knowledge grounding and business accuracy evaluation remain deferred. |
| NFR-15 | Partial | Token and body limits, model unload and CPU smoke measurements are recorded. RAM pressure and sustained efficiency remain open. |
| NFR-16 | Partial | Atomic writes, stale-response rejection and single-process guards are tested. Durable idempotency, authorization and broader database concurrency remain outstanding. |
| FR-02–FR-10, FR-13, FR-15–FR-18 | Deferred or prior-phase coverage only | Voice and call workflows, knowledge and business functions, handoff, administration, interruption handling, and consent and opt-outs received no new acceptance evidence in Phase 07. Prior call metadata coverage is recorded in [Phase 06](phase-06.md). |
| CON-01–CON-05, CON-08 | Verified for Phase 07 | Zero-budget, modular backend-first implementation with local and free-tier validation. No new paid dependencies or billing activation. |
| CON-06, CON-07 | Partial | CPU smoke tests and synthetic-data restrictions were applied. Sustained hardware feasibility and production privacy, consent and telecom compliance remain open. |

### MVP Acceptance Criteria

| Criterion | Status | Phase 07 evidence or remaining work |
|---|---|---|
| AC-01 — Successful AI text conversation | Partial | Live provider responses and service integration verified separately. User-facing workflow remains pending. |
| AC-02–AC-05 — Internet calls, two-way voice and interruption | Deferred | No live media or calling acceptance tests in this phase. |
| AC-06 — Knowledge-grounded business responses | Deferred | Retrieval and knowledge evaluation remain pending. |
| AC-07 — Shared chat and voice context | Partial | Shared service and persisted history tested with both record types. Live cross-channel integration remains pending. |
| AC-08 — Bangla and English communication | Partial | Basic text smoke tests passed in both languages. Comprehensive language quality and speech remain pending. |
| AC-09 — Secure conversation logging | Partial | Persisted messages and sanitized operational logging tested. Customer access and retention controls remain pending. |
| AC-10 — Consent and access control enforcement | Deferred | Phase 06 loopback restrictions remain in place. Product consent and access control enforcement are pending. |
| AC-11 — One concurrent conversation | Partial | One in-process AI turn and inference are enforced. Conversation lifecycle and multi-worker limits remain pending. |
| AC-12 — Zero-cost development | Verified for Phase 07 | Free-tier Gemini validation and local Ollama inference required no new paid dependencies. |

## 5. SAD Alignment and Deviations

- Hybrid inference follows SAD section 6 and ADR-003. Phase 07 defaults to Ollama and opts in to Gemini to preserve the local-development boundary.
- The shared AI service supports ADR-004 and the backend-first approach in ADR-010. Voice integration and streaming client responses remain deferred. Provider calls return complete text responses.
- SQLite and service-owned transactions follow ADR-006. Synchronous SQLAlchemy in worker threads differs from the planned asynchronous driver in SAD section 5. WAL mode from section 8.2 remains pending.
- The process-wide turn and inference guards cover part of ADR-009. The system does not yet enforce a single active conversation across its lifecycle.
- The measured host had 11.75 GiB usable system RAM. The SRS and SAD list an 8 GB baseline. The results characterize the tested host. The Ollama adapter sets context and generation limits. A dedicated inference-thread limit and sustained resource benchmarking remain open.

## 6. Runtime Configuration and Verification Evidence

| Item | Validated configuration or result |
|---|---|
| Gemini | `gemini-3.5-flash-lite`, verified free-tier model availability. Cloud opt-in was limited to the smoke test process. |
| Ollama | 0.40.23 at `http://127.0.0.1:11434`. Runtime status verified environment-backed cloud isolation. |
| Local model | `qwen2.5:1.5b`, Q4_K_M, model ID `65ec06548149`, 986 MB |
| Local resources | CPU inference, zero reported model VRAM during the adapter probes, 11.75 GiB usable host RAM, 4,096 context tokens, `keep_alive=0` |
| Regression | 358 tests passed with one existing Starlette deprecation warning |
| Dependency integrity and schema | PASS. Alembic at HEAD, with no schema drift. |
| Final security source review | PASS for R1.1 in the approved local-development scope. R2 and R3 passed the preceding targeted review. |

| Smoke test | English | Bangla | Scope |
|---|---:|---:|---|
| Gemini adapter | 1.521 s | 0.694 s | Correct short responses, measured with `time.perf_counter()` |
| Ollama secured adapter | 8.253 s | 8.232 s | Correct short responses, including connection-bound verification and a 64-token output cap |
| Native Ollama offline inference | 4.1042533 s | | Single recorded native API test, correct response and successful completion |

The native offline test used Ollama's API directly. Internet disconnection was part of the user-reported procedure and was not independently instrumented. Its elapsed time is a separate observation from the secured-adapter timings. None of these measurements establishes end-to-end chat response-start or audible voice latency.

During the English Ollama adapter test, available system RAM went from 800 MiB to a sampled minimum of 132 MiB and was 548 MiB after completion. The estimated peak drop was 667 MiB using unrounded samples. The Bangla run recorded 609 MiB before, a 669 MiB minimum during, and 752 MiB after. These are system-wide samples and cannot isolate Ollama's memory use.

## 7. Remaining Technical Debt

- The 132 MiB RAM minimum indicates limited headroom for sustained work. Local adapter completion exceeds the 3-second chat response-start target as a duration. End-to-end response-start latency, sustained workloads, and voice feasibility require dedicated benchmarks.
- Durable turn identity and result lookup are pending. Cancellation during the final assistant write can leave the caller unsure whether a reply committed.
- SQLite contention handling, WAL, broader concurrent transaction validation, and migration to the asynchronous database stack remain pending.
- Authentication, resource-level authorization, encrypted customer interfaces, rate limiting, request-size controls, consent, opt-outs, retention and deletion, and other production security controls remain pending.
- Knowledge grounding, language quality, live voice and interruption acceptance tests, and formal offline connectivity measurement remain pending.
- The existing Starlette deprecation warning remains open.

## 8. Financial Summary and Completion Status

Phase 07 maintained the zero-development-budget constraint. Validation used the Gemini free-tier model and a local Ollama runtime. No new paid dependencies or billing activation were required. Free-tier quotas, local capacity and any future operating costs remain relevant to deployment decisions.

Phase 07 implementation, regression validation, provider smoke tests and security remediation are ready for local-development phase close. MVP acceptance and production readiness remain open as recorded in the traceability tables. Commit and remote synchronization remain pending.
