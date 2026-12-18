import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import enable_foreign_keys
from app.repositories import knowledge_approval as approvals
from app.repositories.knowledge import (
    create_chunk,
    create_document,
    delete_chunk,
    delete_document,
    get_chunks,
    get_document,
    update_chunk,
    update_document,
)


INITIAL_REVISION = "01f8d6bf24e6"
KNOWLEDGE_REVISION = "8e1b6e8e2b42"
INITIAL_TABLES = {"customers", "conversations", "messages", "calls", "alembic_version"}
PERSISTENCE_TABLES = INITIAL_TABLES | {
    "knowledge_documents",
    "knowledge_chunks",
    "knowledge_chunks_fts",
    "knowledge_chunks_fts_config",
    "knowledge_chunks_fts_data",
    "knowledge_chunks_fts_docsize",
    "knowledge_chunks_fts_idx",
}
HEAD_TABLES = PERSISTENCE_TABLES | {"knowledge_approvals", "knowledge_facts"}


@pytest.fixture
def migration_database(tmp_path: Path):
    database_path = tmp_path / "migration_test.db"
    database_url = f"sqlite:///{database_path.as_posix()}"

    project_root = Path(__file__).resolve().parents[1]

    env = os.environ.copy()
    env["DATABASE_URL"] = database_url

    def run_alembic(*args: str, expected_error: str | None = None) -> str:
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=project_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

        if expected_error is None:
            assert result.returncode == 0, result.stderr
        else:
            assert result.returncode != 0
            assert expected_error in result.stderr
        return result.stdout

    engine = create_engine(database_url)
    event.listen(engine, "connect", enable_foreign_keys)
    try:
        yield engine, run_alembic
    finally:
        engine.dispose()


def test_migration_reversibility(migration_database):
    engine, run_alembic = migration_database
    run_alembic("upgrade", INITIAL_REVISION)
    assert set(inspect(engine).get_table_names()) == INITIAL_TABLES

    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO customers (name, created_at, updated_at)
            VALUES ('Synthetic customer', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """))

    run_alembic("upgrade", "head")
    assert set(inspect(engine).get_table_names()) == HEAD_TABLES
    assert "(head)" in run_alembic("current")
    run_alembic("check")

    with Session(engine) as db:
        assert db.scalar(text("SELECT name FROM customers")) == "Synthetic customer"
        assert db.execute(text(
            "SELECT voice_consent, voice_opt_out FROM customers"
        )).one() == (0, 0)
        document = create_document(db, title="Example", content="Sample document")
        create_chunk(db, document_id=document.id, chunk_index=0, content="Sample chunk")
        db.commit()

    run_alembic("downgrade", INITIAL_REVISION)
    assert set(inspect(engine).get_table_names()) == INITIAL_TABLES
    assert {"voice_consent", "voice_opt_out"}.isdisjoint(
        column["name"] for column in inspect(engine).get_columns("customers")
    )
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT name FROM customers")) == "Synthetic customer"
        assert connection.scalar(text(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger'"
        )) == 0

    run_alembic("upgrade", "head")
    assert set(inspect(engine).get_table_names()) == HEAD_TABLES
    run_alembic("check")
    with Session(engine) as db:
        assert get_document(db, 1) is None
        document = create_document(db, title="Example", content="Synthetic text")
        chunk = create_chunk(db, document_id=document.id, chunk_index=0, content="Apricot")
        assert matching_chunks(db, "apricot") == [chunk.id]

    run_alembic("downgrade", "base")
    assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM alembic_version")) == 0


@pytest.mark.parametrize(
    ("action", "starting_revision", "target_revision", "expected_tables"),
    [
        ("upgrade", INITIAL_REVISION, KNOWLEDGE_REVISION, PERSISTENCE_TABLES),
        ("downgrade", KNOWLEDGE_REVISION, INITIAL_REVISION, INITIAL_TABLES),
    ],
)
def test_migration_failure_rolls_back_schema_and_revision(
    migration_database, action, starting_revision, target_revision, expected_tables
):
    engine, run_alembic = migration_database
    run_alembic("upgrade", starting_revision)
    if action == "downgrade":
        with engine.begin() as connection:
            document_id = connection.scalar(text("""
                INSERT INTO knowledge_documents (title, content, created_at, updated_at)
                VALUES ('Example', 'Synthetic text', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                RETURNING id
            """))
            chunk_id = connection.scalar(text("""
                INSERT INTO knowledge_chunks (document_id, chunk_index, content)
                VALUES (:document_id, 0, 'Apricot') RETURNING id
            """), {"document_id": document_id})

    schema_query = text("SELECT type, name, sql FROM sqlite_master ORDER BY type, name")
    revision_query = text("SELECT version_num FROM alembic_version")
    error = "synthetic revision update failure"
    with engine.begin() as connection:
        # Abort after the migration has run its DDL and starts updating the revision.
        connection.exec_driver_sql("""
            CREATE TRIGGER fail_revision_update BEFORE UPDATE ON alembic_version
            BEGIN
                SELECT RAISE(ABORT, 'synthetic revision update failure');
            END
        """)
        starting_schema = connection.execute(schema_query).all()

    run_alembic(action, target_revision, expected_error=error)

    with engine.connect() as connection:
        assert connection.execute(schema_query).all() == starting_schema
        assert connection.execute(revision_query).scalars().all() == [starting_revision]
    if action == "downgrade":
        with Session(engine) as db:
            assert matching_chunks(db, "apricot") == [chunk_id]

    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER fail_revision_update")
    run_alembic(action, target_revision)
    assert set(inspect(engine).get_table_names()) == expected_tables
    with engine.connect() as connection:
        assert connection.execute(revision_query).scalars().all() == [target_revision]


def test_offline_migration_sql_wraps_schema_and_revision_in_transaction(migration_database):
    engine, run_alembic = migration_database
    upgrade = run_alembic("upgrade", "head", "--sql")
    downgrade = run_alembic("downgrade", "head:base", "--sql")

    for script in (upgrade, downgrade):
        assert script.lstrip().startswith("BEGIN;")
        assert script.rstrip().endswith("COMMIT;")

    raw_connection = engine.raw_connection()
    try:
        raw_connection.driver_connection.executescript(upgrade)
        assert set(inspect(engine).get_table_names()) == HEAD_TABLES
        raw_connection.driver_connection.executescript(downgrade)
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
    finally:
        raw_connection.close()


def test_approval_migration_preserves_existing_documents_and_fts(migration_database):
    engine, run_alembic = migration_database
    run_alembic("upgrade", KNOWLEDGE_REVISION)
    with engine.begin() as connection:
        document_id = connection.scalar(text("""
            INSERT INTO knowledge_documents (title, content, created_at, updated_at)
            VALUES ('Legacy example', 'Papaya', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            RETURNING id
        """))
        chunk_id = connection.scalar(text("""
            INSERT INTO knowledge_chunks (document_id, chunk_index, content)
            VALUES (:id, 0, 'Papaya') RETURNING id
        """), {"id": document_id})

    run_alembic("upgrade", "head")
    run_alembic("check")
    with Session(engine) as db, db.begin():
        document = get_document(db, document_id)
        assert (document.title, document.content) == ("Legacy example", "Papaya")
        previous_version = document.version_id
        assert len(previous_version) == 32
        assert db.scalar(text("SELECT COUNT(*) FROM knowledge_approvals")) == 0
        assert matching_chunks(db, "papaya") == [chunk_id]
        approval = approvals.create_approval(
            db, document_id=document_id, version_id=previous_version,
            fingerprint=approvals.document_fingerprint(document.title, document.content),
        )
        assert approval is not None
        approvals.create_fact(
            db, approval_id=approval.id, fact_type="return_window_days", return_window_days=7
        )

    run_alembic("downgrade", KNOWLEDGE_REVISION)
    assert set(inspect(engine).get_table_names()) == PERSISTENCE_TABLES
    columns = inspect(engine).get_columns("knowledge_documents")
    assert "version_id" not in {column["name"] for column in columns}
    with Session(engine) as db:
        assert db.scalar(text("SELECT content FROM knowledge_documents")) == "Papaya"
        assert matching_chunks(db, "papaya") == [chunk_id]

    run_alembic("upgrade", "head")
    with Session(engine) as db:
        assert get_document(db, document_id).version_id != previous_version
        assert approvals.get_active_facts(db, document_id) == []
        assert matching_chunks(db, "papaya") == [chunk_id]


@pytest.fixture
def knowledge_session(migration_database):
    engine, run_alembic = migration_database
    run_alembic("upgrade", "head")
    with Session(engine, autoflush=False, expire_on_commit=False) as db:
        yield db


def matching_chunks(db: Session, term: str) -> list[int]:
    return list(db.scalars(text("""
        SELECT rowid FROM knowledge_chunks_fts
        WHERE knowledge_chunks_fts MATCH :term
        ORDER BY rowid
    """), {"term": term}))


def test_knowledge_constraints(knowledge_session):
    db = knowledge_session
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        create_chunk(db, document_id=999, chunk_index=0, content="Orphan")
    db.rollback()

    document = create_document(db, title="Example", content="Synthetic text")
    other = create_document(db, title="Other", content="More synthetic text")
    create_chunk(db, document_id=document.id, chunk_index=1, content="Second")
    first = create_chunk(db, document_id=document.id, chunk_index=0, content="First")
    create_chunk(db, document_id=other.id, chunk_index=0, content="Other first")
    assert [chunk.chunk_index for chunk in get_chunks(db, document.id)] == [0, 1]

    with pytest.raises(IntegrityError, match="UNIQUE"):
        create_chunk(db, document_id=document.id, chunk_index=0, content="Duplicate")
    db.rollback()
    assert get_document(db, document.id) is None
    assert get_chunks(db, document.id) == []
    assert matching_chunks(db, "first") == []
    assert matching_chunks(db, "second") == []


def test_knowledge_index_synchronizes_with_writes_and_rollback(knowledge_session, monkeypatch):
    db = knowledge_session
    created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    updated_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    clock = Mock()
    clock.now.return_value = created_at
    monkeypatch.setattr("app.core.time.datetime", clock)
    document = create_document(db, title="Example", content="Synthetic text")
    second = create_document(db, title="Other", content="More synthetic text")
    assert document.created_at == document.updated_at == created_at.replace(tzinfo=None)
    chunk = create_chunk(db, document_id=document.id, chunk_index=0, content="Café")
    remaining = create_chunk(db, document_id=second.id, chunk_index=0, content="Café")
    other = create_chunk(db, document_id=document.id, chunk_index=1, content="Plum")
    assert matching_chunks(db, "CAFE") == [chunk.id, remaining.id]
    db.commit()

    document_id = document.id
    chunk_id = chunk.id
    other_id = other.id
    remaining_id = remaining.id
    clock.now.return_value = updated_at
    update_document(db, document, title="Updated example", content="Updated synthetic text")
    assert document.updated_at == updated_at.replace(tzinfo=None)
    update_chunk(db, chunk, content="Mango")
    delete_chunk(db, other)
    assert matching_chunks(db, "cafe") == [remaining_id]
    assert matching_chunks(db, "mango") == [chunk_id]
    assert matching_chunks(db, "plum") == []

    db.rollback()
    restored_document = get_document(db, document_id)
    assert restored_document.title == "Example"
    assert restored_document.updated_at == created_at.replace(tzinfo=None)
    assert matching_chunks(db, "cafe") == [chunk_id, remaining_id]
    assert matching_chunks(db, "mango") == []
    assert matching_chunks(db, "plum") == [other_id]

    delete_document(db, document)
    assert get_chunks(db, document_id) == []
    assert matching_chunks(db, "cafe") == [remaining_id]
    assert matching_chunks(db, "plum") == []
    db.rollback()
    assert matching_chunks(db, "cafe") == [chunk_id, remaining_id]
    assert matching_chunks(db, "plum") == [other_id]

    delete_document(db, document)
    db.commit()
    assert get_document(db, document_id) is None
    assert get_chunks(db, document_id) == []
    assert matching_chunks(db, "cafe") == [remaining_id]
    assert matching_chunks(db, "plum") == []
