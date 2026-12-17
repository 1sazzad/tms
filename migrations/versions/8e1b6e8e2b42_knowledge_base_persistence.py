"""Add knowledge base persistence.

Revision ID: 8e1b6e8e2b42
Revises: 01f8d6bf24e6
"""

import sqlalchemy as sa
from alembic import op


revision = "8e1b6e8e2b42"
down_revision = "01f8d6bf24e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "document_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.UniqueConstraint(
            "document_id", "chunk_index", name="uq_knowledge_chunks_document_id_chunk_index"
        ),
    )
    op.execute("""
        CREATE VIRTUAL TABLE knowledge_chunks_fts USING fts5(
            content, content='knowledge_chunks', content_rowid='id', tokenize='unicode61'
        )
    """)
    op.execute("""
        CREATE TRIGGER knowledge_chunks_fts_insert AFTER INSERT ON knowledge_chunks
        BEGIN
            INSERT INTO knowledge_chunks_fts(rowid, content) VALUES (new.id, new.content);
        END
    """)
    op.execute("""
        CREATE TRIGGER knowledge_chunks_fts_update AFTER UPDATE ON knowledge_chunks
        BEGIN
            INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts, rowid, content)
            VALUES ('delete', old.id, old.content);
            INSERT INTO knowledge_chunks_fts(rowid, content) VALUES (new.id, new.content);
        END
    """)
    op.execute("""
        CREATE TRIGGER knowledge_chunks_fts_delete AFTER DELETE ON knowledge_chunks
        BEGIN
            INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts, rowid, content)
            VALUES ('delete', old.id, old.content);
        END
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER knowledge_chunks_fts_delete")
    op.execute("DROP TRIGGER knowledge_chunks_fts_update")
    op.execute("DROP TRIGGER knowledge_chunks_fts_insert")
    op.execute("DROP TABLE knowledge_chunks_fts")
    op.drop_table("knowledge_chunks")
    op.drop_table("knowledge_documents")
