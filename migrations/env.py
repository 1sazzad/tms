from logging.config import fileConfig

from alembic import context

import app.models
from app.core.config import settings
from app.db.base import Base
from app.db.session import engine


config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def include_name(name, type_, parent_names):
    # This revision manages the virtual table and SQLite owns its shadow tables.
    return type_ != "table" or name not in {
        "knowledge_chunks_fts",
        "knowledge_chunks_fts_config",
        "knowledge_chunks_fts_data",
        "knowledge_chunks_fts_docsize",
        "knowledge_chunks_fts_idx",
    }


def run_migrations_offline() -> None:
    context.configure(
        url=settings.DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        transactional_ddl=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    with engine.begin() as connection:
        # sqlite3 legacy transaction mode does not start a transaction for DDL.
        connection.exec_driver_sql("BEGIN")
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            include_name=include_name,
        )

        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
