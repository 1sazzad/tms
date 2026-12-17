# Phase 04 — Database Design and Persistence Layer

## 1. Objective

Implement a reliable, modular and testable persistence layer for the unified AI chat and voice calling agent.

## 2. Technology Stack

- Python 3.11.9
- SQLite
- SQLAlchemy 2.x
- Alembic
- Pytest

## 3. Database Schema

| Entity | Purpose |
|---|---|
| Customer | Customer identity and contact information |
| Conversation | Unified chat and voice conversation records |
| Message | Conversation messages and finalized voice transcripts |
| Call | Incoming and outgoing call metadata |

### Relationships

- Customer to Conversation: One-to-many, optional customer association.
- Conversation to Message: One-to-many.
- Conversation to Call: One-to-zero-or-one.

## 4. Implemented Components

- SQLAlchemy declarative base.
- Database engine and session factory.
- Foreign key enforcement.
- Four database models.
- Four function-based repositories.
- Ten persistence functions.
- Alembic migration configuration.
- Initial database migration.
- Isolated database test fixtures.
- Automated repository, constraint, transaction and migration tests.

## 5. Migration Information

- Initial revision: `01f8d6bf24e6`
- Migration status: HEAD
- Development database: `data/tms.db`
- Schema drift: None detected during validation.
- Upgrade, downgrade and reapplication: Verified.

## 6. Engineering Decisions

- SQLite selected for lightweight local development.
- Synchronous SQLAlchemy sessions.
- Service-controlled transaction boundaries.
- Repository-level flushing without internal commits.
- UTC timestamps stored without timezone offsets.
- Append-only conversation messages.
- No raw audio storage.
- Alembic-managed development schema.
- Function-scoped in-memory databases for persistence testing.
- Temporary file-based databases for migration testing.

## 7. Validation Results

| Test category | Passed |
|---|---:|
| Health | 2 |
| Database fixtures | 3 |
| Repositories | 4 |
| Constraints | 6 |
| Transactions | 3 |
| Migration reversibility | 1 |
| Total | 19 |

- Failed tests: 0
- Test pass rate: 100%
- Latest full-suite execution time: 10.30 seconds.
- Dependency compatibility: Passed during validation.

## 8. Technical Debt and Limitations at Phase 04 Close

- Starlette HTTPX deprecation warning.
- Shared timestamp helper coupling.
- Customer update and hard deletion deferred.
- Data retention and deletion policy pending.
- Legal call and conversation lifecycle transitions pending.
- Voice-only call association validation pending.
- Exhaustive database constraint coverage pending.
- Full SRS/SAD traceability pending.
- Migration reversibility does not guarantee deleted data recovery.

## 9. Financial Summary

- Additional development expenditure: Zero.
- Paid dependencies introduced: None.

## 10. Completion Status

Implementation and automated testing completed.

Phase 04 was committed as `216df5e` and synchronized to GitHub. The commit is an ancestor of the verified `origin/main` tip `b12455e`.

## 11. Proposed Next Phase

Phase 05 — Core Business Logic and Service Layer.

Implement business services, transaction orchestration and lifecycle validation before exposing business operations through API endpoints.

## 12. Phase 05 Reconciliation

### Resolved in Phase 05

- Moved the shared timestamp helper to `app/core/time.py`, removing model coupling while preserving timezone-naive UTC storage.
- Added service validation for call status transitions and conversation termination. Terminal call updates close the associated conversation in the same transaction, and an ongoing call blocks direct conversation termination.
- Enforced voice-only call association in the service. The database separately enforces at most one call per conversation.
- Removed trailing whitespace from the initial migration header. Revision `01f8d6bf24e6` remained at HEAD, and Alembic reported no schema drift.
- The Phase 05 regression baseline is 120 passing tests. Section 7 records the historical Phase 04 results.

### SRS traceability

| Status | Requirements | Evidence or remaining work |
|---|---|---|
| Implemented at this layer | NFR-08, NFR-11 | Modular persistence and services with isolated repository and service tests and workflow integration tests. |
| Partial | FR-03, FR-04 / AC-02, AC-03 | Incoming and outgoing call records and lifecycle validation exist. Internet calling and outbound authorization are pending. |
| Partial | FR-11, FR-14 / AC-07, AC-09 | Chat and voice share persistence models and message history. Cross-channel AI context and secure end-to-end logging are pending. |
| Partial | NFR-06, NFR-09, NFR-16 | No raw audio storage, service errors, rollback tests, and a unique call association provide a foundation. Privacy controls, timeouts, controlled retries, authorization, and concurrent transaction safety remain open. |
| Pending | FR-01, FR-02, FR-05–FR-10, FR-12, FR-13, FR-15–FR-18 / AC-01, AC-04–AC-06, AC-08, AC-10 | AI chat, live voice, knowledge and business workflows, language support, handoff, administration, interruption handling, and consent and opt-outs are outside the implemented persistence and service scope. |
| Pending or unverified | NFR-01–NFR-05, NFR-07, NFR-10, NFR-12–NFR-15, NFR-17 / AC-11 | Security, observability, and AI safety controls remain pending. Performance, production concurrency, availability, scalability, provider portability, usability, and efficiency targets have yet to be demonstrated. The initial single-conversation limit is unenforced. |
| Recorded for Phase 04 | AC-12 | Section 9 records zero additional development expenditure and no paid dependencies for Phase 04. |

### Outstanding technical debt and SAD discrepancies

- The full suite reports a Starlette HTTPX deprecation warning from `TestClient`.
- SAD sections 5 and 8 specify an async database driver and SQLite storage policies. The implementation uses synchronous SQLAlchemy sessions and enables SQLite foreign keys. WAL is not configured.
- Service-level transactions and rollback coverage exist. Concurrent requests are not covered by those tests, and check-then-write operations still need concurrency safeguards and verification.
- The initial single-conversation limit in the SRS (AC-11) and SAD (ADR-009) is pending. The unique call association applies per conversation.
- Outbound authorization, consent, opt-outs, and access controls remain pending (FR-04, FR-18, NFR-05, NFR-06, CON-07 and SAD section 7).
- Data retention and deletion policies remain pending (SAD section 8.2). Customer services support creation and lookup. Customer updates and deletion are deferred.
- Database constraint tests cover selected foreign key, channel, message role, and call constraints. Exhaustive coverage remains pending.
- Only the health API is exposed. The SAD business REST operations, WebSocket signaling, and WebRTC media path remain pending.
