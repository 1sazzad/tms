from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


def test_database_schema(test_engine: Engine):
    tables = set(inspect(test_engine).get_table_names())

    assert tables == {
        "customers",
        "conversations",
        "messages",
        "calls",
        "knowledge_documents",
        "knowledge_chunks",
        "knowledge_approvals",
        "knowledge_facts",
    }


def test_foreign_keys_enabled(db_session: Session):
    result = db_session.execute(
        text("PRAGMA foreign_keys")
    ).scalar()

    assert result == 1


def test_database_is_in_memory(test_engine: Engine):
    assert test_engine.url.database == ":memory:"
