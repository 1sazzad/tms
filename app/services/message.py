from sqlalchemy.orm import Session

from app.models.message import Message
from app.repositories import conversation as conversation_repo
from app.repositories import message as message_repo
from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)


def create_message(
    db: Session,
    *,
    conversation_id: int,
    role: str,
    content: str,
) -> Message:
    with db.begin():
        if role not in {"user", "assistant", "system"}:
            raise ValidationError("Invalid message role")

        if not content.strip():
            raise ValidationError("Message content cannot be empty")

        conversation = conversation_repo.get_conversation(
            db, conversation_id
        )

        if conversation is None:
            raise NotFoundError("Conversation not found")

        if conversation.status != "active":
            raise ConflictError("Conversation is not active")

        return message_repo.create_message(
            db,
            conversation_id=conversation_id,
            role=role,
            content=content,
        )


def get_messages(
    db: Session,
    conversation_id: int,
) -> list[Message]:
    with db.begin():
        conversation = conversation_repo.get_conversation(
            db, conversation_id
        )

        if conversation is None:
            raise NotFoundError("Conversation not found")

        return message_repo.get_messages(
            db, conversation_id
        )