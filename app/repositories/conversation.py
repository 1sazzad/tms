from datetime import datetime

from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.conversation import Conversation


def create_conversation(
    db: Session,
    *,
    channel: str,
    customer_id: int | None = None,
) -> Conversation:
    conversation = Conversation(
        channel=channel,
        customer_id=customer_id,
    )
    db.add(conversation)
    db.flush()
    return conversation


def get_conversation(
    db: Session,
    conversation_id: int,
    *,
    fresh: bool = False,
) -> Conversation | None:
    return db.get(Conversation, conversation_id, populate_existing=fresh)


def finish_conversation(
    db: Session,
    conversation: Conversation,
    *,
    status: str = "completed",
    ended_at: datetime | None = None,
) -> Conversation:
    if status not in {"completed", "failed"}:
        raise ValueError("Invalid terminal status")

    conversation.status = status
    conversation.ended_at = ended_at if ended_at is not None else utc_now()

    db.flush()
    return conversation
