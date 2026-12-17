"""Approve reviewed facts through trusted local callers."""

from collections.abc import Mapping
from contextlib import closing, nullcontext
from dataclasses import dataclass
from decimal import Decimal
from sqlite3 import SQLITE_CONSTRAINT_UNIQUE

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.repositories import knowledge as documents
from app.repositories import knowledge_approval as repository
from app.repositories.knowledge_approval import FactType
from app.schemas.base import SQLITE_MAX_ID
from app.services.exceptions import ConflictError, NotFoundError, ValidationError


FactValue = int | Decimal | tuple[int, int]
_FACT_TYPES = ("return_window_days", "delivery_fee_bdt", "support_hours")


@dataclass(frozen=True, slots=True)
class ResolvedFact:
    fact_type: FactType
    value: FactValue
    document_id: int
    approval_id: int
    document_version_id: str
    document_fingerprint: str


def approve_document(
    db: Session,
    document_id: int,
    *,
    expected_version_id: str,
    expected_fingerprint: str,
    facts: Mapping[FactType, FactValue],
) -> int:
    _validate_id(document_id, "Document")
    _validate_hex(expected_version_id, 32, "Document version")
    _validate_hex(expected_fingerprint, 64, "Document fingerprint")
    if not isinstance(facts, Mapping) or not 1 <= len(facts) <= len(_FACT_TYPES):
        raise ValidationError("Provide one to three distinct typed facts")
    reviewed_facts = tuple(facts.items())
    for fact_type, value in reviewed_facts:
        _validate_fact(fact_type, value)

    with db.begin():
        try:
            approval = repository.create_approval(
                db, document_id=document_id, version_id=expected_version_id,
                fingerprint=expected_fingerprint,
            )
        except IntegrityError as error:
            if getattr(error.orig, "sqlite_errorcode", None) != SQLITE_CONSTRAINT_UNIQUE:
                raise
            raise ConflictError("Document already has an active approval") from None
        if approval is None:
            if documents.get_document(db, document_id, refresh=True) is None:
                raise NotFoundError("Knowledge document not found")
            raise ConflictError("Reviewed document version or fingerprint no longer matches")

        for fact_type, value in reviewed_facts:
            repository.create_fact(
                db, approval_id=approval.id, fact_type=fact_type, **{fact_type: value}
            )
        return approval.id


def revoke_approval(db: Session, approval_id: int) -> bool:
    """Return whether an active approval was revoked."""
    _validate_id(approval_id, "Approval")
    with db.begin():
        return repository.revoke_approval(db, approval_id)


def resolve_fact(db: Session, fact_type: FactType) -> ResolvedFact | None:
    """Resolve agreement among verified approvals, choosing the lowest document ID."""
    if fact_type not in _FACT_TYPES:
        raise ValidationError("Unsupported knowledge fact type")

    transaction = nullcontext() if db.in_transaction() else db.begin()
    with transaction, closing(repository.iter_active_facts_by_type(db, fact_type)) as candidates:
        resolved = None
        for candidate in candidates:
            fact = candidate.fact
            if fact_type == "return_window_days":
                value = fact.return_window_days
            elif fact_type == "delivery_fee_bdt":
                value = fact.delivery_fee_bdt
            else:
                value = (fact.support_open_minute, fact.support_close_minute)

            if resolved is None:
                resolved = ResolvedFact(
                    fact_type, value, candidate.document_id, fact.approval_id,
                    candidate.version_id, candidate.fingerprint,
                )
            elif value != resolved.value:
                raise ConflictError("Active knowledge facts disagree")
        return resolved


def _validate_id(value: int, label: str) -> None:
    if type(value) is not int or not 1 <= value <= SQLITE_MAX_ID:
        raise ValidationError(f"{label} ID must be a positive SQLite integer")


def _validate_hex(value: str, length: int, label: str) -> None:
    if (
        not isinstance(value, str) or len(value) != length
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValidationError(f"{label} must be {length} lowercase hexadecimal characters")


def _validate_fact(fact_type: FactType, value: FactValue) -> None:
    match fact_type:
        case "return_window_days":
            if type(value) is not int or not 0 <= value <= SQLITE_MAX_ID:
                raise ValidationError("Return window must be a nonnegative integer in days")
        case "delivery_fee_bdt":
            try:
                repository.delivery_fee_to_paisa(value)
            except ValueError as error:
                raise ValidationError(str(error)) from None
        case "support_hours":
            if (
                not isinstance(value, tuple) or len(value) != 2
                or any(type(minute) is not int or not 0 <= minute < 1440 for minute in value)
                or value[0] == value[1]
            ):
                raise ValidationError("Support hours require distinct opening and closing minutes of day")
        case _:
            raise ValidationError("Unsupported knowledge fact type")
