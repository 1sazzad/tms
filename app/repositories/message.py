from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import LargeBinary, case, cast, delete, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.time import utc_now
from app.models.conversation import Conversation
from app.models.message import Message


def _expired_voice_messages():
    cutoff = utc_now() - timedelta(days=settings.VOICE_TRANSCRIPT_RETENTION_DAYS)
    voice_ids = select(Conversation.id).where(Conversation.channel == "voice")
    return (Message.created_at <= cutoff) & Message.conversation_id.in_(voice_ids)


def purge_expired_voice_messages(db: Session) -> None:
    with db.begin():
        db.execute(delete(Message).where(_expired_voice_messages()))


def create_message(
    db: Session,
    *,
    conversation_id: int,
    role: str,
    content: str,
) -> Message:
    message = Message(
        conversation_id=conversation_id,
        role=role,
        content=content,
    )
    db.add(message)
    db.flush()
    return message


def get_messages(
    db: Session,
    conversation_id: int,
) -> list[Message]:
    statement = (
        select(Message)
        .where(Message.conversation_id == conversation_id, ~_expired_voice_messages())
        .order_by(Message.created_at, Message.id)
    )

    return list(db.scalars(statement).all())


@dataclass(frozen=True, slots=True)
class HistoryMessage:
    id: int
    role: str
    content: str


def get_context_history(
    db: Session, conversation_id: int, *, byte_limit: int
) -> tuple[HistoryMessage, ...] | None:
    """Return ordered user and assistant messages, or None for oversized history."""
    history = (
        select(Message.id, Message.role, Message.content, Message.created_at)
        .where(
            Message.conversation_id == conversation_id,
            Message.role.in_(("user", "assistant")),
            ~_expired_voice_messages(),
        )
        .order_by(Message.created_at, Message.id)
        .limit(byte_limit + 1)
        .subquery()
    )
    content_bytes = func.sum(func.length(cast(history.c.content, LargeBinary))).over()
    statement = select(
        history.c.id,
        history.c.role,
        case((content_bytes <= byte_limit, history.c.content)),
    ).order_by(history.c.created_at, history.c.id)
    rows = db.execute(statement).all()
    if len(rows) > byte_limit or (rows and rows[0][2] is None):
        return None
    return tuple(HistoryMessage(*row) for row in rows)
