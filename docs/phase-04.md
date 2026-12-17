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

## 8. Technical Debt and Limitations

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

Final Git synchronization pending.

## 11. Proposed Next Phase

Phase 05 — Core Business Logic and Service Layer.

Implement business services, transaction orchestration and lifecycle validation before exposing business operations through API endpoints.