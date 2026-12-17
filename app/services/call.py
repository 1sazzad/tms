from sqlalchemy.orm import Session

from app.models.call import Call
from app.repositories import call as repository
from app.repositories import conversation as conversation_repo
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


def create_call(
    db: Session,
    *,
    conversation_id: int,
    direction: str,
) -> Call:
    with db.begin():
        if direction not in {"incoming", "outgoing"}:
            raise ValidationError("Invalid call direction")

        conversation = conversation_repo.get_conversation(
            db, conversation_id
        )

        if conversation is None:
            raise NotFoundError("Conversation not found")

        if conversation.channel != "voice":
            raise ValidationError("Call requires a voice conversation")

        if conversation.status != "active":
            raise ConflictError("Conversation is not active")

        if repository.get_call(db, conversation_id) is not None:
            raise ConflictError("Conversation already has a call")

        return repository.create_call(
            db,
            conversation_id=conversation_id,
            direction=direction,
        )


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
    with db.begin():
        if status not in _ALLOWED_TRANSITIONS:
            raise ValidationError("Invalid call status")

        call = repository.get_call(db, conversation_id)

        if call is None:
            raise NotFoundError("Call not found")

        if status not in _ALLOWED_TRANSITIONS[call.status]:
            raise ConflictError(
                f"Invalid call transition: {call.status} -> {status}"
            )

        conversation = conversation_repo.get_conversation(
            db, conversation_id
        )

        if conversation is None:
            raise NotFoundError("Conversation not found")

        if conversation.channel != "voice":
            raise ValidationError("Call requires a voice conversation")

        if conversation.status != "active":
            raise ConflictError("Conversation is not active")

        repository.update_call_status(
            db, call, status=status
        )

        if status in _TERMINAL_CONVERSATION_STATUS:
            conversation_repo.finish_conversation(
                db,
                conversation,
                status=_TERMINAL_CONVERSATION_STATUS[status],
            )

        return call