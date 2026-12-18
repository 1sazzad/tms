from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.call import Call
from app.repositories import call as repository
from app.repositories import conversation as conversation_repo
from app.services.voice_access import require_permission
from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)


_ALLOWED_TRANSITIONS = {
    "pending": frozenset({"ringing", "cancelled", "failed"}),
    "ringing": frozenset({
        "connected", "cancelled", "missed", "failed"
    }),
    "connected": frozenset({"completed", "failed"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "missed": frozenset(),
}

_TERMINAL_CONVERSATION_STATUS = {
    "completed": "completed",
    "cancelled": "completed",
    "missed": "completed",
    "failed": "failed",
}


def _require_call_slot(db: Session, conversation_id: int) -> None:
    active = select(Call.id).where(
        Call.conversation_id != conversation_id, Call.status.in_(("ringing", "connected"))
    ).limit(1)
    if db.scalar(active) is not None:
        raise ConflictError("Another call is active")


def create_call(
    db: Session,
    *,
    conversation_id: int,
    direction: str,
    ring_immediately: bool = False,
) -> Call:
    with db.begin():
        if direction not in {"incoming", "outgoing"}:
            raise ValidationError("Invalid call direction")
        # Serialize call creation and dispatch permission with concurrent writes.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")

        conversation = conversation_repo.get_conversation(
            db, conversation_id, fresh=True
        )

        if conversation is None:
            raise NotFoundError("Conversation not found")

        if conversation.channel != "voice":
            raise ValidationError("Call requires a voice conversation")

        if conversation.status != "active":
            raise ConflictError("Conversation is not active")

        if repository.get_call(db, conversation_id) is not None:
            raise ConflictError("Conversation already has a call")

        if direction == "outgoing" or ring_immediately:
            require_permission(db, conversation.customer_id)

        if ring_immediately:
            _require_call_slot(db, conversation_id)
        call = repository.create_call(
            db,
            conversation_id=conversation_id,
            direction=direction,
        )
        if ring_immediately:
            repository.update_call_status(db, call, status="ringing")
        return call


def get_call(
    db: Session,
    conversation_id: int,
) -> Call:
    with db.begin():
        call = repository.get_call(db, conversation_id)

        if call is None:
            raise NotFoundError("Call not found")

        return call


def update_call_status(
    db: Session,
    conversation_id: int,
    *,
    status: str,
) -> Call:
    return _write_status(db, conversation_id, status=status)


def connect_call(
    db: Session, conversation_id: int, *, accepted: bool, media_ready: Callable[[], bool]
) -> Call:
    if not accepted:
        raise ConflictError("Call acceptance is required")
    return _write_status(db, conversation_id, status="connected", media_ready=media_ready)


def finish_call(db: Session, conversation_id: int, *, status: str) -> Call:
    """Commit the first terminal outcome and return it on a retry."""
    if status not in _TERMINAL_CONVERSATION_STATUS:
        raise ValidationError("Invalid terminal call status")
    return _write_status(db, conversation_id, status=status, idempotent=True)


def _write_status(
    db: Session, conversation_id: int, *, status: str,
    media_ready: Callable[[], bool] | None = None, idempotent: bool = False,
) -> Call:
    with db.begin():
        if status not in _ALLOWED_TRANSITIONS:
            raise ValidationError("Invalid call status")
        # Lock the state read and both terminal writes against other transactions.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")

        call = repository.get_call(db, conversation_id)

        if call is None:
            raise NotFoundError("Call not found")

        if idempotent and call.status in _TERMINAL_CONVERSATION_STATUS:
            return call
        if idempotent and call.status == "connected" and status in {"cancelled", "missed"}:
            # A connection can commit just before its signaling task is interrupted.
            status = "completed"
        if status not in _ALLOWED_TRANSITIONS[call.status]:
            raise ConflictError(
                f"Invalid call transition: {call.status} -> {status}"
            )

        conversation = conversation_repo.get_conversation(
            db, conversation_id, fresh=True
        )

        if conversation is None:
            raise NotFoundError("Conversation not found")

        if conversation.channel != "voice":
            raise ValidationError("Call requires a voice conversation")

        if conversation.status != "active":
            raise ConflictError("Conversation is not active")

        if status == "connected" or (status == "ringing" and call.direction == "outgoing"):
            require_permission(db, conversation.customer_id)
        if status in {"ringing", "connected"}:
            _require_call_slot(db, conversation_id)
        if status == "connected" and (media_ready is None or not media_ready()):
            raise ConflictError("Accepted WebRTC media must be ready before connecting")

        repository.update_call_status(
            db, call, status=status
        )

        if status in _TERMINAL_CONVERSATION_STATUS:
            conversation_repo.finish_conversation(
                db,
                conversation,
                status=_TERMINAL_CONVERSATION_STATUS[status],
                ended_at=call.ended_at,
            )

        return call


def require_media_activation(db: Session, conversation_id: int) -> None:
    _require_live_call(db, conversation_id, "connected")


def authorize_voice_turn(db: Session, conversation_id: int, customer_id: int) -> None:
    _check_live_call(db, conversation_id, "connected", customer_id=customer_id)


def require_signaling_permission(db: Session, conversation_id: int) -> None:
    _require_live_call(db, conversation_id, "ringing")


def _require_live_call(db: Session, conversation_id: int, status: str) -> None:
    with db.begin():
        _check_live_call(db, conversation_id, status)


def _check_live_call(
    db: Session, conversation_id: int, status: str, *, customer_id: int | None = None
) -> None:
    call = repository.get_call(db, conversation_id)
    conversation = conversation_repo.get_conversation(db, conversation_id)
    if (
        call is None or conversation is None or conversation.channel != "voice"
        or (customer_id is not None and conversation.customer_id != customer_id)
    ):
        raise NotFoundError("Call not found")
    if call.status != status or conversation.status != "active":
        raise ConflictError(f"Call is not {status}")
    require_permission(db, conversation.customer_id)
