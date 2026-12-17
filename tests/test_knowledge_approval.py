from decimal import Decimal
from hashlib import sha256

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.knowledge import KnowledgeApproval, KnowledgeFact
from app.repositories import knowledge_approval as repository
from app.services import knowledge, knowledge_retrieval


@pytest.fixture
def approval_db(migrated_engine):
    with Session(migrated_engine, autoflush=False, expire_on_commit=False) as db:
        yield db


def approve(db, document):
    approval = repository.create_approval(
        db, document_id=document.id, version_id=document.version_id,
        fingerprint=repository.document_fingerprint(document.title, document.content),
    )
    assert approval is not None
    return approval


def test_fingerprint_is_stable_and_preserves_reviewed_bytes():
    fingerprint = repository.document_fingerprint
    assert fingerprint("নীতিমালা", "৭ দিন") == sha256('["নীতিমালা","৭ দিন"]'.encode("utf-8")).hexdigest()
    assert fingerprint("ab", "c") != fingerprint("a", "bc")
    assert fingerprint("Title", "content") != fingerprint("title", "content")
    assert fingerprint("Title", "content") != fingerprint("Title", "content\n")
    assert fingerprint("Title", "é") != fingerprint("Title", "e\u0301")


def test_typed_facts_and_explicit_revocation(approval_db):
    db = approval_db
    document = knowledge.create_document(db, title="Example", content="Synthetic policy")
    with db.begin():
        assert repository.get_active_facts(db, document.id) == []
        approval = approve(db, document)
        repository.create_fact(
            db, approval_id=approval.id, fact_type="return_window_days", return_window_days=7
        )
        fee = repository.create_fact(
            db, approval_id=approval.id, fact_type="delivery_fee_bdt",
            delivery_fee_bdt=Decimal("90071992547409.93"),
        )
        repository.create_fact(
            db, approval_id=approval.id, fact_type="support_hours", support_hours=(540, 1080)
        )
    with db.begin():
        facts = {fact.fact_type: fact for fact in repository.get_active_facts(db, document.id)}
        assert facts["return_window_days"].return_window_days == 7
        assert facts["delivery_fee_bdt"].delivery_fee_bdt == Decimal("90071992547409.93")
        assert db.scalar(text(
            "SELECT typeof(delivery_fee_paisa) FROM knowledge_facts WHERE id = :id"
        ), {"id": fee.id}) == "integer"
        hours = facts["support_hours"]
        assert (hours.support_open_minute, hours.support_close_minute) == (540, 1080)
        assert repository.revoke_approval(db, approval.id)
        assert not repository.revoke_approval(db, approval.id)
        assert repository.get_active_facts(db, document.id) == []
        assert db.get(KnowledgeFact, fee.id) is not None
        assert approve(db, document).id != approval.id


@pytest.mark.parametrize("fields", [
    {"fact_type": "warranty"},
    {"fact_type": "return_window_days"},
    {"fact_type": "return_window_days", "return_window_days": -1},
    {"fact_type": "return_window_days", "return_window_days": 1.5},
    {"fact_type": "return_window_days", "return_window_days": 7, "delivery_fee_paisa": 20},
    {"fact_type": "delivery_fee_bdt", "delivery_fee_paisa": 1.5},
    {"fact_type": "support_hours", "support_open_minute": 60},
    {"fact_type": "support_hours", "support_open_minute": 60, "support_close_minute": 1440},
])
def test_database_rejects_invalid_typed_fact(approval_db, fields):
    db = approval_db
    document = knowledge.create_document(db, title="Example", content="Synthetic policy")
    with db.begin():
        approval = approve(db, document)
    with pytest.raises(IntegrityError, match="ck_knowledge_facts_typed_value"), db.begin():
        db.add(KnowledgeFact(approval_id=approval.id, **fields))


@pytest.mark.parametrize("amount", [Decimal("80.001"), Decimal("NaN"), Decimal("-1"), 80.0])
def test_delivery_fee_rejects_rounding_and_invalid_values(approval_db, amount):
    with pytest.raises(ValueError, match="Delivery fee"):
        repository.create_fact(
            approval_db, approval_id=1, fact_type="delivery_fee_bdt", delivery_fee_bdt=amount
        )
    assert not approval_db.in_transaction()


def test_approval_and_fact_constraints(approval_db):
    db = approval_db
    document = knowledge.create_document(db, title="Example", content="Synthetic policy")
    with db.begin():
        assert repository.create_approval(
            db, document_id=document.id, version_id=document.version_id, fingerprint="0" * 64
        ) is None
        approval = approve(db, document)
        repository.create_fact(
            db, approval_id=approval.id, fact_type="return_window_days", return_window_days=7
        )
    with pytest.raises(IntegrityError, match="UNIQUE"), db.begin():
        approve(db, document)
    with pytest.raises(IntegrityError, match="UNIQUE"), db.begin():
        repository.create_fact(
            db, approval_id=approval.id, fact_type="return_window_days", return_window_days=30
        )
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), db.begin():
        repository.create_fact(
            db, approval_id=999, fact_type="return_window_days", return_window_days=7
        )
    with pytest.raises(IntegrityError, match="ck_knowledge_approvals_fingerprint"), db.begin():
        repository.revoke_approval(db, approval.id)
        db.execute(text("""
            INSERT INTO knowledge_approvals
                (document_id, document_version_id, document_fingerprint, approved_at)
            VALUES (:id, :version_id, 'invalid', CURRENT_TIMESTAMP)
        """), {"id": document.id, "version_id": document.version_id})


def test_active_facts_exclude_approval_with_mismatched_fingerprint(approval_db):
    db = approval_db
    document = knowledge.create_document(db, title="Example", content="Current text")
    with db.begin():
        approval_id = db.scalar(text("""
            INSERT INTO knowledge_approvals
                (document_id, document_version_id, document_fingerprint, approved_at)
            VALUES (:id, :version_id, :digest, CURRENT_TIMESTAMP) RETURNING id
        """), {
            "id": document.id, "version_id": document.version_id,
            "digest": repository.document_fingerprint("Example", "Different reviewed text"),
        })
        repository.create_fact(
            db, approval_id=approval_id, fact_type="return_window_days", return_window_days=7
        )
        assert repository.get_active_facts(db, document.id) == []


@pytest.mark.parametrize("replacement", ["Synthetic policy", "Replacement policy"])
def test_replacement_revokes_approval_even_with_identical_content(approval_db, replacement):
    db = approval_db
    document = knowledge.create_document(db, title="Example", content="Synthetic policy")
    previous_version = document.version_id
    previous_fingerprint = repository.document_fingerprint(document.title, document.content)
    with db.begin():
        approval = approve(db, document)
        repository.create_fact(
            db, approval_id=approval.id, fact_type="return_window_days", return_window_days=7
        )

    updated = knowledge.update_document(db, document.id, title="Example", content=replacement)
    assert updated.version_id != previous_version
    with db.begin():
        db.refresh(approval)
        assert approval.revoked_at >= approval.approved_at
        assert approval.document_fingerprint == previous_fingerprint
        assert repository.get_active_facts(db, document.id) == []
        assert repository.create_approval(
            db, document_id=document.id, version_id=previous_version, fingerprint=previous_fingerprint
        ) is None
    with pytest.raises(IntegrityError, match="current document version"), db.begin():
        db.execute(text("""
            INSERT INTO knowledge_approvals
                (document_id, document_version_id, document_fingerprint, approved_at)
            VALUES (:id, :version_id, :fingerprint, CURRENT_TIMESTAMP)
        """), {"id": document.id, "version_id": previous_version, "fingerprint": previous_fingerprint})
    with pytest.raises(IntegrityError, match="immutable"), db.begin():
        db.execute(text("UPDATE knowledge_approvals SET revoked_at = NULL WHERE id = :id"),
                   {"id": approval.id})


def test_create_approval_rechecks_version_after_concurrent_replacement(approval_db):
    db = approval_db
    document = knowledge.create_document(db, title="Example", content="Synthetic policy")
    version = document.version_id
    digest = repository.document_fingerprint(document.title, document.content)
    document_id = document.id
    replacements = []

    def replace_before_insert(_connection, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO knowledge_approvals"):
            with Session(db.bind, expire_on_commit=False) as other:
                changed = knowledge.update_document(
                    other, document_id, title="Example", content="Synthetic policy"
                )
                replacements.append(changed.version_id)

    event.listen(db.bind, "before_cursor_execute", replace_before_insert)
    try:
        with db.begin():
            assert repository.create_approval(
                db, document_id=document_id, version_id=version, fingerprint=digest
            ) is None
    finally:
        event.remove(db.bind, "before_cursor_execute", replace_before_insert)
    assert len(replacements) == 1 and replacements[0] != version


def test_replacement_failure_rolls_back_version_facts_and_search(approval_db, monkeypatch):
    db = approval_db
    document = knowledge.create_document(db, title="Example", content="Papaya")
    document_id, version = document.id, document.version_id
    with db.begin():
        approval = approve(db, document)
        repository.create_fact(
            db, approval_id=approval.id, fact_type="return_window_days", return_window_days=7
        )

    def fail_to_write_chunks(*_args, **_kwargs):
        raise RuntimeError("synthetic replacement failure")

    monkeypatch.setattr(knowledge.repository, "create_chunk", fail_to_write_chunks)
    with pytest.raises(RuntimeError, match="synthetic replacement failure"):
        knowledge.update_document(db, document_id, title="Changed", content="Mango")

    with db.begin():
        db.refresh(document)
        db.refresh(approval)
        assert document.version_id == version
        assert approval.revoked_at is None
        assert [fact.return_window_days for fact in repository.get_active_facts(db, document_id)] == [7]
    assert knowledge_retrieval.search_knowledge(db, "papaya")[0].document_id == document_id
    assert knowledge_retrieval.search_knowledge(db, "mango") == []


def test_document_deletion_cascades_and_reused_id_does_not_reuse_approval(approval_db):
    db = approval_db
    document = knowledge.create_document(db, title="Example", content="Papaya")
    document_id, previous_version = document.id, document.version_id
    with db.begin():
        approval = approve(db, document)
        approval_id = approval.id
        repository.create_fact(
            db, approval_id=approval.id, fact_type="return_window_days", return_window_days=7
        )

    knowledge.delete_document(db, document_id)
    with db.begin():
        assert not db.scalars(select(KnowledgeApproval)).all()
        assert not db.scalars(select(KnowledgeFact)).all()
    assert knowledge_retrieval.search_knowledge(db, "papaya") == []

    replacement = knowledge.create_document(db, title="Example", content="Papaya")
    assert replacement.id == document_id
    assert replacement.version_id != previous_version
    with db.begin():
        assert repository.get_active_facts(db, document_id) == []
        assert approve(db, replacement).id > approval_id
