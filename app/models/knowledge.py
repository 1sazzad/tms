from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import utc_now
from app.db.base import Base


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    version_id: Mapped[str] = mapped_column(
        String(32), default=lambda: uuid4().hex, server_default=""
    )
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "chunk_index", name="uq_knowledge_chunks_document_id_chunk_index"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE")
    )
    chunk_index: Mapped[int]
    content: Mapped[str] = mapped_column(Text)


class KnowledgeApproval(Base):
    __tablename__ = "knowledge_approvals"
    __table_args__ = (
        CheckConstraint(
            "length(document_fingerprint) = 64 AND document_fingerprint NOT GLOB '*[^0-9a-f]*'",
            name="ck_knowledge_approvals_fingerprint",
        ),
        Index(
            "uq_knowledge_approvals_active_document", "document_id",
            unique=True, sqlite_where=text("revoked_at IS NULL"),
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True
    )
    document_version_id: Mapped[str] = mapped_column(String(32))
    document_fingerprint: Mapped[str] = mapped_column(String(64))
    approved_at: Mapped[datetime] = mapped_column(default=utc_now)
    revoked_at: Mapped[datetime | None]


class KnowledgeFact(Base):
    __tablename__ = "knowledge_facts"
    __table_args__ = (
        UniqueConstraint("approval_id", "fact_type", name="uq_knowledge_facts_approval_type"),
        CheckConstraint(
            """
            (fact_type = 'return_window_days'
                AND typeof(return_window_days) = 'integer' AND return_window_days >= 0
                AND delivery_fee_paisa IS NULL
                AND support_open_minute IS NULL AND support_close_minute IS NULL)
            OR
            (fact_type = 'delivery_fee_bdt'
                AND typeof(delivery_fee_paisa) = 'integer' AND delivery_fee_paisa >= 0
                AND return_window_days IS NULL
                AND support_open_minute IS NULL AND support_close_minute IS NULL)
            OR
            (fact_type = 'support_hours'
                AND typeof(support_open_minute) = 'integer'
                AND typeof(support_close_minute) = 'integer'
                AND support_open_minute BETWEEN 0 AND 1439
                AND support_close_minute BETWEEN 0 AND 1439
                AND support_open_minute <> support_close_minute
                AND return_window_days IS NULL AND delivery_fee_paisa IS NULL)
            """,
            name="ck_knowledge_facts_typed_value",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    approval_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_approvals.id", ondelete="CASCADE")
    )
    fact_type: Mapped[str] = mapped_column(String(32))
    return_window_days: Mapped[int | None]
    delivery_fee_paisa: Mapped[int | None]
    support_open_minute: Mapped[int | None]
    support_close_minute: Mapped[int | None]

    @property
    def delivery_fee_bdt(self) -> Decimal | None:
        if self.delivery_fee_paisa is None:
            return None
        taka, paisa = divmod(self.delivery_fee_paisa, 100)
        return Decimal(f"{taka}.{paisa:02d}")
