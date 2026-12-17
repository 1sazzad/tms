from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.customer import utc_now


class Conversation(Base):
    __tablename__ = "conversations"

    __table_args__ = (
        CheckConstraint(
            "channel IN ('chat', 'voice')",
            name="ck_conversations_channel",
        ),
        CheckConstraint(
            "status IN ('active', 'completed', 'failed')",
            name="ck_conversations_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("customers.id"), index=True
    )

    channel: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(
        String(20), default="active"
    )

    created_at: Mapped[datetime] = mapped_column(
        default=utc_now
    )
    ended_at: Mapped[datetime | None]