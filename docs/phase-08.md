# Phase 08 — REST Chat API

## 1. Objective and Scope

Expose AI text conversation through the local REST API using the provider selection, conversation history and persistence established in [Phase 07](phase-07.md). This phase covers loopback-only development with synthetic data. The approved decision is to retain REST and defer WebSocket and true token streaming.

## 2. Implemented Components

`POST /api/v1/conversations/{conversation_id}/chat` takes a positive conversation ID in the path and a JSON object containing only `content`. The API rejects extra fields, blank text and text above the configured UTF-8 byte cap derived from `AI_MAX_CONTEXT_TOKENS`. It assigns the `user` role internally. The orchestrator separately checks the overall inference context budget.

On success, HTTP 201 returns `conversation_id`, `user_message_id`, `assistant_message_id` and `content` containing the complete assistant reply.

| HTTP status | Condition |
|---|---|
| 404 | Conversation missing |
| 409 | Conversation conflict or AI busy |
| 422 | Invalid path or body, service validation failure or inference context limit |
| 502 | Invalid provider response |
| 503 | Provider unavailable or rate limited |
| 504 | Inference timeout |
| 500 | Provider authentication or configuration failure, or unexpected failure |

| File | Responsibility |
|---|---|
| `app/api/chat.py` | Async chat endpoint, route-scoped error handling and OpenAPI contract |
| `app/schemas/chat.py` | Request validation and success and error schemas |
| `app/api/dependencies.py` | Injectable AI service with the existing orchestrator and configured providers |
| `app/api/exception_handlers.py` | Chat-specific status mapping and sanitized error responses |
| `app/main.py` | Chat router registration under the existing loopback middleware |
| `tests/test_chat_api.py` | Deterministic REST tests for validation, status mapping, history, injection, persistence, concurrency and loopback access |

The endpoint delegates to `AIService.generate_reply()`. The service owns the separate user and assistant transactions and uses bounded, ordered history. Before writing the reply, it rechecks the conversation state and history snapshot. The process-wide turn and inference guards continue to apply across requests. The orchestrator owns provider selection and its existing conditional fallback. The route adds no automatic retries.

## 3. Security Review

The source review passed for the approved loopback-only synthetic-data development scope. The middleware checks the ASGI peer and the supported startup disables proxy-header processing. The REST tests cover non-loopback rejection with spoofed forwarding headers. Chat validation and provider errors use fixed public messages, and unexpected-error diagnostics omit exception text. The secured Ollama adapter retains its connection-bound environment-backed cloud disable and local-model checks before prompt dispatch.

The decoded content cap applies after the framework buffers and parses the body. A raw HTTP request-body limit remains pending. The local review covers the existing access boundary. Production authentication, authorization, privacy and security controls remain pending.

## 4. SRS Traceability

Identifiers follow [SRS v1.0](srs.md). Verified status applies within Phase 08's local-development scope.

| Requirement | Status | Evidence or remaining work |
|---|---|---|
| FR-01 | Verified | Both live providers completed three text turns through the REST API using the actual app and AI service. |
| FR-11 | Partial | Ordered history carried context across REST turns. Live cross-channel context remains unverified. |
| FR-12, NFR-14 | Partial | Both providers handled the basic English and Bangla prompts. Comprehensive quality, accessibility and speech remain unverified. |
| FR-14 | Partial | Each smoke-test database persisted six messages in order. Secure customer access, retention and deletion remain pending. |
| NFR-01 | Unverified | The three-second response-start target was outside the measurement. Live results record full response completion through an in-process ASGI client. |
| NFR-02–NFR-04, NFR-07 | Deferred | Voice latency, production concurrency, availability and scalability require later validation. |
| NFR-05, NFR-06, NFR-17 | Partial | Local source review passed. Production authentication, authorization, encryption, privacy, consent and broader AI safety validation remain pending. |
| NFR-08, NFR-11, NFR-13 | Verified | REST uses injectable, independently testable service and provider boundaries. Both providers ran through the same API. |
| NFR-09, NFR-12 | Partial | Status mapping and sanitized diagnostics are covered. Live cloud-to-local fallback through REST was not exercised, and production monitoring remains pending. |
| NFR-10 | Deferred | Knowledge grounding and business accuracy evaluation remain outside this phase. |
| NFR-15 | Partial | Sequential completion times and Ollama RAM samples were recorded. Sustained hardware feasibility remains unverified. |
| NFR-16 | Partial | Service-owned writes, stale-reply rejection and in-process guards are covered. Cancellation ambiguity, durable idempotency and production authorization remain pending. |
| FR-02–FR-10, FR-13, FR-15–FR-18 | Deferred | Phase 08 adds no acceptance evidence for these functions. Earlier-phase evidence remains in the relevant phase documents. |
| CON-01, CON-05 | Verified | No new paid dependencies or billing activation. The configured Gemini key's billing tier remains independently unverified. |
| CON-02, CON-04, CON-08 | Verified | The phase reused the existing local stack and added the REST integration incrementally. |
| CON-03, CON-06, CON-07 | Partial | Local development controls and sequential resource measurements were exercised. Gemini billing tier, sustained hardware feasibility and production privacy and compliance remain unverified. |

### MVP Acceptance Criteria

| Criterion | Status | Phase 08 evidence or remaining work |
|---|---|---|
| AC-01 — Successful AI text conversation | Verified | Three successful REST turns per live provider through the actual FastAPI application. External client-to-API networking was outside the smoke tests. |
| AC-02–AC-05 — Internet calls, two-way voice and interruption | Deferred | No live media or calling validation in this phase. |
| AC-06 — Knowledge-grounded business responses | Deferred | Retrieval and knowledge evaluation remain pending. |
| AC-07 — Shared chat and voice context | Partial | Same-conversation REST context was demonstrated. Live cross-channel context remains unverified. |
| AC-08 — Bangla and English communication | Partial | Both providers recalled the synthetic name and replied in Bangla when prompted. Comprehensive language and speech evaluation remain pending. |
| AC-09 — Secure conversation logging | Partial | Ordered persistence and sanitized diagnostic handling were verified within local scope. Production access, retention and privacy controls remain pending. |
| AC-10 — Consent and access control enforcement | Deferred | The existing loopback boundary applies. Product consent and access enforcement remain pending. |
| AC-11 — One concurrent conversation | Partial | Overlapping AI turns are rejected in one process. Conversation lifecycle and multi-worker enforcement remain pending. |
| AC-12 — Zero-cost development | Partial | No new paid dependencies or billing activation. Gemini billing tier remains independently unverified. |

## 5. SAD Alignment and Decisions

- The endpoint extends the conversation REST surface in [SAD v1.0](sad.md), section 9.2, and follows ADR-007 and ADR-010. REST is retained. WebSocket and true token streaming are deferred.
- The existing hybrid orchestrator and shared AI service follow ADR-003 and ADR-004. The live checks selected each provider separately. The configured fallback remains in place.
- Service-owned SQLite persistence follows ADR-006. The loopback boundary follows ADR-008. Per-process admission covers part of ADR-009, with conversation lifecycle and multi-worker enforcement still pending.

## 6. Regression and Live Validation

| Check | Result |
|---|---|
| Regression | 385 tests passed, 27 more than Phase 07. One existing Starlette deprecation warning remained. |
| Dependency integrity | PASS |
| Schema consistency | PASS |
| Source security review | PASS for loopback-only synthetic-data development |

Both smoke tests used an in-process ASGI client, the actual FastAPI app and AI service, synthetic data and a fresh isolated database for each provider. The Gemini run made live requests to Google's provider API with cloud inference enabled only in the smoke process. The Ollama run used the existing secured adapter over loopback, with cloud inference disabled and `qwen2.5:1.5b` selected. Provider logs confirmed which provider served each turn. The tests exercised live provider connections. The incoming REST requests did not travel over an external network or through a separately hosted FastAPI listener.

| Turn | Prompt | Gemini completion (ms) | Ollama completion (ms) | HTTP, both | User / assistant IDs, both |
|---|---|---:|---:|---:|---|
| 1 | My name is Rahim. | 6089.7 | 5151.8 | 201 | 1 / 2 |
| 2 | What is my name? | 6463.0 | 4531.9 | 201 | 3 / 4 |
| 3 | আমার নাম কী? | 5803.6 | 5641.0 | 201 | 5 / 6 |

Each provider recalled Rahim's name in both follow-ups and answered the Bangla prompt in Bangla. Each database contained exactly six messages in order, alternating user and assistant. The saved content and IDs matched the request and response pairs. The temporary databases were removed. These results establish basic English and Bangla communication and context retention for the smoke prompts. Comprehensive language quality remains unverified.

The sequential Ollama run recorded a minimum of **1507 MiB of available system RAM**. This system-wide sample describes the tested host and workload. Sustained hardware feasibility remains unverified. The timings measure full REST response completion, including provider inference and persistence. The three-second response-start target and token streaming were outside the measurement.

## 7. Remaining Technical Debt

- The three-second response-start target, live cross-channel context and live cloud-to-local fallback through REST remain unverified.
- A raw HTTP request-body limit remains pending.
- Cancellation can leave the user message saved. A client disconnect does not guarantee cancellation, and a write in progress can finish after cancellation. Repeating a request can create another turn. Durable idempotency and result lookup remain pending.
- Production authentication, authorization, privacy, consent and security remain pending.
- Sustained hardware feasibility and comprehensive language quality remain unverified.
- The existing Starlette deprecation warning remains open.

## 8. Financial Summary and Completion Status

No new paid dependencies were introduced and no billing was activated. The live Gemini run succeeded using the configured credentials. The project's Gemini billing tier was not independently verified.

The REST integration, regression checks, source review and three-turn provider smoke tests passed within the approved local-development scope. Remaining MVP and production criteria are recorded in the traceability tables.
