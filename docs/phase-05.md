# Phase 05 — Core Business Logic and Service Layer

## 1. Objective and Scope

Add a service layer over Phase 04 persistence for customer records, chat and voice conversations, messages, and call metadata. This phase covers business validation and transaction orchestration. Business API endpoints, live calling, and AI orchestration are future work.

## 2. Implemented Services

| Service | Responsibilities |
|---|---|
| Customer | Create and retrieve customers. Trim optional contact fields, convert blank values to null, and enforce field length limits. |
| Conversation | Create and retrieve chat or voice conversations, validate optional customer associations, and enforce termination rules. |
| Message | Append messages with a supported role and nonblank content to active conversations. Retrieve history for an existing conversation. |
| Call | Create and retrieve call records by conversation ID. Validate direction, conversation eligibility, and status transitions. |

## 3. Service Architecture and Transactions

Function-based services accept a synchronous SQLAlchemy session and own transaction boundaries through `Session.begin()`. Repositories query and flush changes within the service transaction. Successful operations commit, and exceptions trigger rollback. Integration tests exercise chat and voice workflows and verify rollback and recovery after an injected call-termination failure.

## 4. Conversation Lifecycle

- New chat and voice conversations start as `active`.
- An active conversation can transition to `completed` or `failed`. Direct termination defaults to `completed`.
- A call in `pending`, `ringing`, or `connected` blocks direct termination.
- Terminal conversations reject repeated termination and new messages. Existing message history remains available.

## 5. Call Lifecycle

New calls start in `pending`. The matrix lists every allowed destination. All other transitions, including transitions to the current state, are rejected.

| Current state | Allowed destinations |
|---|---|
| `pending` | `ringing`, `cancelled`, `failed` |
| `ringing` | `connected`, `cancelled`, `missed`, `failed` |
| `connected` | `completed`, `failed` |
| `completed` | None |
| `failed` | None |
| `cancelled` | None |
| `missed` | None |

## 6. Voice Association and Terminal Synchronization

Call creation and status updates require an existing active voice conversation. The service rejects duplicate call creation, and the database enforces at most one call per conversation. A terminal call update closes its conversation in the same transaction. Call states `completed`, `cancelled`, and `missed` map to conversation state `completed`. Call state `failed` maps to conversation state `failed`.

## 7. Exception Hierarchy

`ServiceError` extends `Exception` and has three direct subclasses.

| Exception | Meaning |
|---|---|
| `NotFoundError` | A requested or referenced entity is missing. |
| `ValidationError` | An input value or business association is invalid. |
| `ConflictError` | The operation conflicts with existing data or current lifecycle state. |

## 8. SRS Traceability

| Status | SRS IDs | Phase 05 evidence or remaining work |
|---|---|---|
| Implemented at this layer | NFR-08, NFR-11 | Modular services and repositories, isolated tests, and integration tests. |
| Met for this phase | CON-01, CON-05, AC-12 | Zero additional expenditure and no new dependencies. |
| Partial | FR-03, FR-04 | Incoming and outgoing call records and lifecycle rules exist. Live internet calls and outbound authorization are pending, so AC-02 and AC-03 remain open. |
| Partial | FR-11, FR-14 | Shared persistence models and message history exist. Cross-channel AI context and secure conversation logging remain pending under AC-07 and AC-09. |
| Partial | NFR-06, NFR-09, NFR-16 | Service errors, rollback, unique call association, and storage without raw audio provide a foundation. Privacy controls, timeout and retry policies, authorization, and concurrent transaction safety remain open. |
| Pending | FR-01, FR-02, FR-05–FR-10, FR-12, FR-13, FR-15–FR-18 | AI chat, live voice, knowledge and business workflows, language support, handoff, administration, interruption handling, and consent and opt-outs remain open. Related acceptance criteria include AC-01, AC-04–AC-06, AC-08, and AC-10. |
| Pending or unverified | NFR-01–NFR-05, NFR-07, NFR-10, NFR-12–NFR-15, NFR-17, CON-07, AC-11 | Product security, privacy and telecommunications compliance, observability, AI safety, and single-conversation enforcement remain open. Performance, concurrency, availability, scalability, accuracy, portability, usability, and efficiency targets remain unverified. |

## 9. Engineering Decisions and SAD Deviations

- Retained synchronous SQLAlchemy and SQLite from Phase 04. SAD section 5 specifies the asynchronous `aiosqlite` driver.
- Enabled SQLite foreign keys through the application engine. WAL mode required by SAD section 8.2 is pending.
- Kept business rules in services and persistence in repositories. Terminal call and conversation updates share one transaction.
- Preserved timezone-naive UTC timestamps, append-only messages, and the existing schema.

## 10. Resolved Technical Debt

- Moved `utc_now()` to `app/core/time.py` and removed the dependency on the customer model for timestamp generation.
- Implemented call and conversation lifecycle validation and voice-only call association.
- Removed trailing whitespace in the initial migration header while preserving its behavior and revision.
- Renamed the call test fixture to `call_conversation_id` to reflect the identifier it returns.

## 11. Outstanding Technical Debt and Limitations

- Starlette `TestClient` reports an HTTPX deprecation warning.
- Synchronous database access differs from the approved SAD. SQLite WAL configuration is pending.
- Concurrent transaction safety remains unverified. Check-then-write operations need safeguards and concurrent tests.
- The initial single-conversation limit is pending (AC-11, SAD ADR-009). The database uniqueness constraint applies to calls per conversation.
- Outbound authorization, consent, opt-outs, and access control enforcement remain pending.
- Data retention and deletion policies remain pending. Customer update and deletion operations are deferred.
- Exhaustive database constraint coverage remains pending.
- The API exposes health checks. Business REST operations, WebSocket signaling, and WebRTC media are pending.

## 12. Final Validation Results

| Check | Verified result |
|---|---|
| Python | 3.11.9 |
| Full regression | 120 passed, 0 failed in 16.42 seconds |
| Test growth | 19 in Phase 04, 101 added in Phase 05 |
| Call service | 67 passed, including 49 source and target state combinations |
| Service integration | 3 passed |
| Alembic | `01f8d6bf24e6` at HEAD, with no schema drift |
| Dependency check | No conflicts |
| SQLite via application engine | Foreign keys enabled, integrity check returned `ok`, foreign key check found no violations |

The full regression run reported one Starlette HTTPX deprecation warning.

## 13. Financial Summary

- Additional development expenditure was zero.
- Added dependencies totaled zero.

## 14. Completion Status

Phase 05 implementation and validation are complete. Final Git synchronization is pending.

## 15. Proposed Next Phase

Phase 06 — expose the validated business services through API endpoints. Define request and response contracts, map service errors to HTTP responses, and verify endpoint behavior with API tests.
