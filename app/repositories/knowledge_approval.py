import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Context, Decimal
from typing import Literal

from sqlalchemy import insert, literal, select, update
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.knowledge import KnowledgeApproval, KnowledgeDocument, KnowledgeFact
from app.schemas.base import SQLITE_MAX_ID


FactType = Literal["return_window_days", "delivery_fee_bdt", "support_hours"]


@dataclass(frozen=True, slots=True)
class VerifiedFact:
    fact: KnowledgeFact
    document_id: int
    version_id: str
    fingerprint: str


def document_fingerprint(title: str, content: str) -> str:
    payload = json.dumps([title, content], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def create_approval(
    db: Session, *, document_id: int, version_id: str, fingerprint: str
) -> KnowledgeApproval | None:
    document = select(KnowledgeDocument).where(
        KnowledgeDocument.id == document_id, KnowledgeDocument.version_id == version_id
    )
    snapshot = db.execute(
        document.with_only_columns(KnowledgeDocument.title, KnowledgeDocument.content)
    ).one_or_none()
    if snapshot is None or document_fingerprint(*snapshot) != fingerprint:
        return None

    # Recheck the version in the INSERT so an intervening replacement cannot be approved.
    statement = insert(KnowledgeApproval).from_select(
        ["document_id", "document_version_id", "document_fingerprint", "approved_at"],
        document.with_only_columns(
            KnowledgeDocument.id, KnowledgeDocument.version_id, literal(fingerprint), literal(utc_now())
        ),
    ).returning(KnowledgeApproval)
    return db.scalars(statement).one_or_none()


def revoke_approval(db: Session, approval_id: int) -> bool:
    result = db.execute(
        update(KnowledgeApproval)
        .where(KnowledgeApproval.id == approval_id, KnowledgeApproval.revoked_at.is_(None))
        .values(revoked_at=utc_now())
    )
    return result.rowcount == 1


def create_fact(
    db: Session,
    *,
    approval_id: int,
    fact_type: FactType,
    return_window_days: int | None = None,
    delivery_fee_bdt: Decimal | None = None,
    support_hours: tuple[int, int] | None = None,
) -> KnowledgeFact:
    opens, closes = support_hours if support_hours is not None else (None, None)
    fact = KnowledgeFact(
        approval_id=approval_id,
        fact_type=fact_type,
        return_window_days=return_window_days,
        delivery_fee_paisa=(
            delivery_fee_to_paisa(delivery_fee_bdt) if delivery_fee_bdt is not None else None
        ),
        support_open_minute=opens,
        support_close_minute=closes,
    )
    db.add(fact)
    db.flush()
    return fact


def delivery_fee_to_paisa(amount: Decimal) -> int:
    if not isinstance(amount, Decimal) or not amount.is_finite() or not 0 <= amount <= SQLITE_MAX_ID:
        raise ValueError("Delivery fee must be a finite nonnegative Decimal within SQLite range")
    quantized = amount.quantize(Decimal("0.01"), context=Context(prec=21))
    numerator, denominator = quantized.as_integer_ratio()
    paisa = numerator * 100 // denominator
    if amount != quantized or paisa > SQLITE_MAX_ID:
        raise ValueError("Delivery fee must fit in whole paisa within SQLite range")
    return paisa


def get_active_facts(db: Session, document_id: int) -> list[KnowledgeFact]:
    statement = _active_fact_query().where(
        KnowledgeDocument.id == document_id
    ).order_by(KnowledgeFact.fact_type)
    return [candidate.fact for candidate in _verified_facts(db, statement)]


def iter_active_facts_by_type(db: Session, fact_type: FactType) -> Iterator[VerifiedFact]:
    statement = (
        _active_fact_query()
        .where(KnowledgeFact.fact_type == fact_type)
        .order_by(KnowledgeDocument.id, KnowledgeApproval.id)
        .execution_options(yield_per=1)
    )
    return _verified_facts(db, statement)


def _active_fact_query():
    return (
        select(
            KnowledgeFact, KnowledgeDocument.id, KnowledgeApproval.document_version_id,
            KnowledgeApproval.document_fingerprint,
            KnowledgeDocument.title, KnowledgeDocument.content,
        )
        .join(KnowledgeApproval, KnowledgeApproval.id == KnowledgeFact.approval_id)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeApproval.document_id)
        .where(
            KnowledgeApproval.revoked_at.is_(None),
            KnowledgeApproval.document_version_id == KnowledgeDocument.version_id,
        )
        .execution_options(populate_existing=True)
    )


def _verified_facts(db: Session, statement) -> Iterator[VerifiedFact]:
    with db.execute(statement) as rows:
        for fact, document_id, version_id, fingerprint, title, content in rows:
            if document_fingerprint(title, content) == fingerprint:
                yield VerifiedFact(fact, document_id, version_id, fingerprint)
