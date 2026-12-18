from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.call import Call


def create_call(
    db: Session,
    *,
    conversation_id: int,
    direction: str,
) -> Call:
    call = Call(
        conversation_id=conversation_id,
        direction=direction,
    )
    db.add(call)
    db.flush()
    return call


def get_call(
    db: Session,
    conversation_id: int,
) -> Call | None:
    statement = (
        select(Call).where(Call.conversation_id == conversation_id)
        .execution_options(populate_existing=True)
    )

    return db.scalars(statement).one_or_none()


def update_call_status(
    db: Session,
    call: Call,
    *,
    status: str,
) -> Call:
    call.status = status

    if status == "connected" and call.started_at is None:
        call.started_at = utc_now()

    if status in {
        "completed", "failed", "cancelled", "missed"
    } and call.ended_at is None:
        call.ended_at = utc_now()

    db.flush()
    return call
