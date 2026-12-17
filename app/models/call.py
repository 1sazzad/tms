from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.customer import utc_now


class Call(Base):
    __tablename__ = "calls"

    __table_args__ = (
        CheckConstraint(
            "direction IN ('incoming', 'outgoing')",
            name="ck_calls_direction",
        ),
        CheckConstraint(
            "status IN ('pending', 'ringing', 'connected', "
            "'completed', 'failed', 'cancelled', 'missed')",
            name="ck_calls_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id"), unique=True
    )

    direction: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(
        String(20), default="pending"
    )

    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]

    created_at: Mapped[datetime] = mapped_column(
        default=utc_now
    )