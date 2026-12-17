from sqlalchemy.orm import Session

from app.models.conversation import Conversation
from app.models.customer import utc_now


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
) -> Conversation | None:
    return db.get(Conversation, conversation_id)


def finish_conversation(
    db: Session,
    conversation: Conversation,
    *,
    status: str = "completed",
) -> Conversation:
    if status not in {"completed", "failed"}:
        raise ValueError("Invalid terminal status")

    conversation.status = status
    conversation.ended_at = utc_now()

    db.flush()
    return conversation