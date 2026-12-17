"""Add version-bound knowledge approvals and typed facts.

Revision ID: ba318b0f432d
Revises: 8e1b6e8e2b42
"""

import sqlalchemy as sa
from alembic import op


revision = "ba318b0f432d"
down_revision = "8e1b6e8e2b42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_documents",
        sa.Column("version_id", sa.String(32), nullable=False, server_default=""),
    )
    op.execute("UPDATE knowledge_documents SET version_id = lower(hex(randomblob(16)))")
    op.create_table(
        "knowledge_approvals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "document_id", sa.Integer(), sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("document_version_id", sa.String(32), nullable=False),
        sa.Column("document_fingerprint", sa.String(64), nullable=False),
        sa.Column("approved_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime()),
        sa.CheckConstraint(
            "length(document_fingerprint) = 64 AND document_fingerprint NOT GLOB '*[^0-9a-f]*'",
            name="ck_knowledge_approvals_fingerprint",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_knowledge_approvals_document_id", "knowledge_approvals", ["document_id"])
    op.create_index(
        "uq_knowledge_approvals_active_document", "knowledge_approvals", ["document_id"],
        unique=True, sqlite_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "knowledge_facts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "approval_id", sa.Integer(), sa.ForeignKey("knowledge_approvals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("fact_type", sa.String(32), nullable=False),
        sa.Column("return_window_days", sa.Integer()),
        sa.Column("delivery_fee_paisa", sa.Integer()),
        sa.Column("support_open_minute", sa.Integer()),
        sa.Column("support_close_minute", sa.Integer()),
        sa.UniqueConstraint("approval_id", "fact_type", name="uq_knowledge_facts_approval_type"),
        sa.CheckConstraint(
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
    op.execute("""
        CREATE TRIGGER knowledge_documents_assign_version AFTER INSERT ON knowledge_documents
        WHEN NEW.version_id = ''
        BEGIN
            UPDATE knowledge_documents SET version_id = lower(hex(randomblob(16)))
            WHERE id = NEW.id;
        END
    """)
    op.execute("""
        CREATE TRIGGER knowledge_documents_replace_version AFTER UPDATE OF title, content
        ON knowledge_documents
        BEGIN
            UPDATE knowledge_approvals
            SET revoked_at = max(approved_at, strftime('%Y-%m-%d %H:%M:%f', 'now'))
            WHERE document_id = NEW.id AND revoked_at IS NULL;
            UPDATE knowledge_documents SET version_id = lower(hex(randomblob(16)))
            WHERE id = NEW.id;
        END
    """)
    op.execute("""
        CREATE TRIGGER knowledge_approvals_require_current_version BEFORE INSERT ON knowledge_approvals
        WHEN NEW.document_version_id IS NOT (
            SELECT version_id FROM knowledge_documents WHERE id = NEW.document_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'Approval requires current document version');
        END
    """)
    op.execute("""
        CREATE TRIGGER knowledge_approvals_preserve_review BEFORE UPDATE ON knowledge_approvals
        WHEN NEW.document_id IS NOT OLD.document_id
            OR NEW.document_version_id IS NOT OLD.document_version_id
            OR NEW.document_fingerprint IS NOT OLD.document_fingerprint
            OR NEW.approved_at IS NOT OLD.approved_at
            OR (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NOT OLD.revoked_at)
        BEGIN
            SELECT RAISE(ABORT, 'Knowledge approval review and revocation are immutable');
        END
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER knowledge_approvals_preserve_review")
    op.execute("DROP TRIGGER knowledge_approvals_require_current_version")
    op.execute("DROP TRIGGER knowledge_documents_replace_version")
    op.execute("DROP TRIGGER knowledge_documents_assign_version")
    op.drop_table("knowledge_facts")
    op.drop_table("knowledge_approvals")
    op.drop_column("knowledge_documents", "version_id")
