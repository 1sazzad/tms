from decimal import Decimal

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.knowledge import KnowledgeApproval, KnowledgeFact
from app.repositories import knowledge_approval as repository
from app.services import knowledge, knowledge_approval as service
from app.services.exceptions import ConflictError, NotFoundError, ValidationError


@pytest.fixture
def db(migrated_engine):
    with Session(migrated_engine, autoflush=False, expire_on_commit=False) as session:
        yield session


def snapshot(document):
    return {
        "expected_version_id": document.version_id,
        "expected_fingerprint": repository.document_fingerprint(document.title, document.content),
    }


def approve(db, document, **facts):
    return service.approve_document(db, document.id, **snapshot(document), facts=facts)


@pytest.mark.parametrize("facts", [
    {},
    {"warranty": 7},
    {"return_window_days": True},
    {"return_window_days": -1},
    {"return_window_days": 2**63},
    {"delivery_fee_bdt": 80.0},
    {"delivery_fee_bdt": Decimal("80.001")},
    {"delivery_fee_bdt": Decimal("NaN")},
    {"support_hours": (540,)},
    {"support_hours": (True, 1080)},
    {"support_hours": (540, 540)},
    {"support_hours": (540, 1440)},
])
def test_invalid_fact_sets_leave_no_approval(db, facts):
    document = knowledge.create_document(db, title="Example", content="Synthetic review")
    with pytest.raises(ValidationError):
        approve(db, document, **facts)
    assert not db.in_transaction()
    with db.begin():
        assert db.scalar(select(func.count()).select_from(KnowledgeApproval)) == 0
        assert db.scalar(select(func.count()).select_from(KnowledgeFact)) == 0


@pytest.mark.parametrize("override", [
    {"document_id": True},
    {"expected_version_id": "1" * 31},
    {"expected_fingerprint": "g" * 64},
])
def test_invalid_review_identifiers_are_rejected_before_transaction(db, override):
    document = knowledge.create_document(db, title="Example", content="Synthetic review")
    params = {"document_id": document.id, **snapshot(document), **override}
    with pytest.raises(ValidationError):
        service.approve_document(db, **params, facts={"return_window_days": 7})
    assert not db.in_transaction()


def test_approval_publishes_typed_facts_with_review_provenance(db):
    document = knowledge.create_document(db, title="Example", content="Synthetic review")
    digest = snapshot(document)["expected_fingerprint"]
    approval_id = approve(
        db, document, return_window_days=7, delivery_fee_bdt=Decimal("80.01"),
        support_hours=(540, 1080),
    )

    for fact_type, expected in (
        ("return_window_days", 7), ("delivery_fee_bdt", Decimal("80.01")),
        ("support_hours", (540, 1080)),
    ):
        result = service.resolve_fact(db, fact_type)
        assert result == service.ResolvedFact(
            fact_type, expected, document.id, approval_id, document.version_id, digest
        )
    with pytest.raises(ConflictError, match="already has an active approval"):
        approve(db, document, return_window_days=30)
    assert service.resolve_fact(db, "return_window_days").value == 7


def test_failed_second_fact_rolls_back_approval_and_first_fact(db):
    document = knowledge.create_document(db, title="Example", content="Synthetic review")
    document_id, reviewed = document.id, snapshot(document)
    with db.begin():
        db.execute(text("""
            CREATE TRIGGER fail_delivery_fact BEFORE INSERT ON knowledge_facts
            WHEN NEW.fact_type = 'delivery_fee_bdt'
            BEGIN
                SELECT RAISE(ABORT, 'synthetic fact insertion failure');
            END
        """))
    with pytest.raises(IntegrityError, match="synthetic fact insertion failure"):
        service.approve_document(
            db, document_id, **reviewed,
            facts={"return_window_days": 7, "delivery_fee_bdt": Decimal("80")},
        )
    with Session(db.bind) as observer:
        assert observer.scalar(select(func.count()).select_from(KnowledgeApproval)) == 0
        assert observer.scalar(select(func.count()).select_from(KnowledgeFact)) == 0
    assert service.approve_document(db, document_id, **reviewed, facts={"return_window_days": 7})


def test_missing_stale_and_mismatched_reviews_cannot_publish(db):
    document = knowledge.create_document(db, title="Example", content="Synthetic review")
    document_id, old = document.id, snapshot(document)
    with pytest.raises(NotFoundError):
        service.approve_document(db, 2, **old, facts={"return_window_days": 7})
    with pytest.raises(ConflictError, match="version or fingerprint"):
        service.approve_document(
            db, document_id, expected_version_id=old["expected_version_id"],
            expected_fingerprint="0" * 64, facts={"return_window_days": 7},
        )

    knowledge.update_document(db, document_id, title="Example", content="Synthetic review")
    with pytest.raises(ConflictError, match="version or fingerprint"):
        service.approve_document(db, document_id, **old, facts={"return_window_days": 7})
    assert service.resolve_fact(db, "return_window_days") is None


def test_concurrent_replacement_between_fingerprint_read_and_approval_write(db):
    document = knowledge.create_document(db, title="Example", content="Synthetic review")
    document_id = document.id
    old = snapshot(document)
    replaced = []

    def replace_before_insert(_connection, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO knowledge_approvals"):
            with Session(db.bind, expire_on_commit=False) as concurrent:
                replacement = knowledge.update_document(
                    concurrent, document_id, title="Example", content="Synthetic review"
                )
                replaced.append(replacement.version_id)

    event.listen(db.bind, "before_cursor_execute", replace_before_insert)
    try:
        with pytest.raises(ConflictError, match="version or fingerprint"):
            service.approve_document(db, document_id, **old, facts={"return_window_days": 7})
    finally:
        event.remove(db.bind, "before_cursor_execute", replace_before_insert)

    assert len(replaced) == 1 and replaced[0] != old["expected_version_id"]
    assert service.resolve_fact(db, "return_window_days") is None
    with db.begin():
        assert db.scalar(select(func.count()).select_from(KnowledgeApproval)) == 0


def test_conflict_fails_closed_and_agreement_uses_stable_document_order(db):
    first = knowledge.create_document(db, title="First", content="Synthetic return notice")
    second = knowledge.create_document(db, title="Second", content="Synthetic return terms")
    conflicting = knowledge.create_document(db, title="Third", content="Conflicting synthetic policy")
    second_id = approve(db, second, return_window_days=7)
    first_id = approve(db, first, return_window_days=7)
    conflicting_id = approve(db, conflicting, return_window_days=30)

    with pytest.raises(ConflictError, match="disagree"):
        service.resolve_fact(db, "return_window_days")
    assert service.revoke_approval(db, conflicting_id)
    assert service.resolve_fact(db, "return_window_days").approval_id == first_id
    assert service.revoke_approval(db, first_id)
    assert service.resolve_fact(db, "return_window_days").approval_id == second_id
    assert not service.revoke_approval(db, first_id)
    assert not service.revoke_approval(db, conflicting_id + 1)


def test_stale_and_wrong_fingerprint_approvals_do_not_create_resolution_conflicts(db):
    genuine = knowledge.create_document(db, title="Genuine", content="Reviewed")
    stale = knowledge.create_document(db, title="Stale", content="Synthetic stale source")
    unverified = knowledge.create_document(db, title="Unverified", content="Synthetic unverified source")
    genuine_id = approve(db, genuine, return_window_days=7)
    approve(db, stale, return_window_days=365)
    with db.begin():
        db.execute(text("UPDATE knowledge_documents SET version_id = :version WHERE id = :id"),
                   {"version": "f" * 32, "id": stale.id})
        approval_id = db.scalar(text("""
            INSERT INTO knowledge_approvals
                (document_id, document_version_id, document_fingerprint, approved_at)
            VALUES (:id, :version, :digest, CURRENT_TIMESTAMP) RETURNING id
        """), {"id": unverified.id, "version": unverified.version_id, "digest": "0" * 64})
        repository.create_fact(
            db, approval_id=approval_id, fact_type="return_window_days", return_window_days=365
        )

    assert service.resolve_fact(db, "return_window_days").approval_id == genuine_id
    assert service.revoke_approval(db, genuine_id)
    assert service.resolve_fact(db, "return_window_days") is None


def test_policy_update_requires_separate_review_and_approval(db):
    document = knowledge.create_document(db, title="Returns", content="7 days")
    original_id = approve(db, document, return_window_days=7)
    assert service.resolve_fact(db, "return_window_days").value == 7
    assert service.resolve_fact(db, "delivery_fee_bdt") is None

    updated = knowledge.update_document(db, document.id, title="Returns", content="14 days")
    assert service.resolve_fact(db, "return_window_days") is None
    assert not service.revoke_approval(db, original_id)
    revised_id = approve(db, updated, return_window_days=14)
    result = service.resolve_fact(db, "return_window_days")
    assert result.value == 14
    assert result.approval_id == revised_id
    assert result.document_version_id == updated.version_id
