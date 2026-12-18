from sqlalchemy.orm import Session

from app.models.conversation import Conversation
from app.repositories import call as call_repo
from app.repositories import conversation as repository
from app.repositories import customer as customer_repo
from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)


def create_conversation(
    db: Session,
    *,
    channel: str,
    customer_id: int | None = None,
) -> Conversation:
    with db.begin():
        if channel not in {"chat", "voice"}:
            raise ValidationError("Invalid conversation channel")

        if customer_id is not None:
            if customer_repo.get_customer(db, customer_id) is None:
                raise NotFoundError("Customer not found")

        return repository.create_conversation(
            db,
            channel=channel,
            customer_id=customer_id,
        )


def get_conversation(
    db: Session,
    conversation_id: int,
) -> Conversation:
    with db.begin():
        conversation = repository.get_conversation(
            db, conversation_id
        )

        if conversation is None:
            raise NotFoundError("Conversation not found")

        return conversation


def finish_conversation(
    db: Session,
    conversation_id: int,
    *,
    status: str = "completed",
) -> Conversation:
    with db.begin():
        if status not in {"completed", "failed"}:
            raise ValidationError("Invalid terminal status")

        # A call may start concurrently with the standalone conversation finish.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        conversation = repository.get_conversation(
            db, conversation_id, fresh=True
        )

        if conversation is None:
            raise NotFoundError("Conversation not found")

        if conversation.status != "active":
            raise ConflictError("Conversation is not active")

        call = call_repo.get_call(db, conversation_id)

        if call is not None and call.status in {
            "pending", "ringing", "connected"
        }:
            raise ConflictError("Conversation has an ongoing call")

        return repository.finish_conversation(
            db, conversation, status=status
        )
