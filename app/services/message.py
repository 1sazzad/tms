from collections.abc import Callable

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.ai.exceptions import LLMContextLimitError
from app.models.message import Message
from app.repositories import conversation as conversation_repo
from app.repositories import message as message_repo
from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceError,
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

        _require_active_conversation(db, conversation_id)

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


def _require_active_conversation(db: Session, conversation_id: int) -> None:
    conversation = conversation_repo.get_conversation(db, conversation_id)
    if conversation is None:
        raise NotFoundError("Conversation not found")
    if conversation.status != "active":
        raise ConflictError("Conversation is not active")


def _reserve_write_transaction(db: Session) -> None:
    # Reserve SQLite's write transaction before the validation reads so
    # another message append or conversation termination cannot interleave.
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")


def create_ai_user_message(
    db: Session, *, conversation_id: int, content: str,
    authorize: Callable[[Session, int], None] | None = None,
) -> int:
    try:
        with db.begin():
            if not content.strip():
                raise ValidationError("Message content cannot be empty")
            _reserve_write_transaction(db)
            _require_active_conversation(db, conversation_id)
            if authorize is not None:
                authorize(db, conversation_id)
            user_message = message_repo.create_message(
                db, conversation_id=conversation_id, role="user", content=content
            )
            return user_message.id
    except SQLAlchemyError:
        # Database exceptions can include bound message content.
        pass
    raise ServiceError("Could not save the AI user message")


def get_turn_history(
    db: Session, *, conversation_id: int, user_message_id: int, byte_limit: int
) -> tuple[message_repo.HistoryMessage, ...]:
    with db.begin():
        _require_active_conversation(db, conversation_id)
        history = message_repo.get_context_history(db, conversation_id, byte_limit=byte_limit)
        if history is None:
            raise LLMContextLimitError("Conversation history exceeds the inference context budget")
        if not history or history[-1].id != user_message_id or history[-1].role != "user":
            raise ConflictError("Conversation history changed before inference")
        return history


def create_assistant_reply(
    db: Session,
    *,
    conversation_id: int,
    content: str | Callable[[Session], str],
    expected_history: tuple[message_repo.HistoryMessage, ...],
    byte_limit: int,
    authorize: Callable[[Session, int], None] | None = None,
) -> int:
    with db.begin():
        if isinstance(content, str) and not content.strip():
            raise ValidationError("Message content cannot be empty")
        _reserve_write_transaction(db)
        _require_active_conversation(db, conversation_id)
        if authorize is not None:
            authorize(db, conversation_id)
        history = message_repo.get_context_history(db, conversation_id, byte_limit=byte_limit)
        if not history or history != expected_history or history[-1].role != "user":
            raise ConflictError("Conversation history changed during inference")
        if callable(content):
            content = content(db)
            if not content.strip():
                raise ValidationError("Message content cannot be empty")
        reply = message_repo.create_message(
            db, conversation_id=conversation_id, role="assistant", content=content
        )
        return reply.id
