"""Persist customer voice preferences."""

from alembic import op
import sqlalchemy as sa


revision = "e7f4ad219c80"
down_revision = "ba318b0f432d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "customers", sa.Column("voice_consent", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(
        "customers", sa.Column("voice_opt_out", sa.Boolean(), nullable=False, server_default=sa.false())
    )


def downgrade() -> None:
    op.drop_column("customers", "voice_opt_out")
    op.drop_column("customers", "voice_consent")
