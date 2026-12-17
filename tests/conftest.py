from collections.abc import Generator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models
from app.db import session
from app.db.base import Base
from app.db.session import enable_foreign_keys


@pytest.fixture
def migrated_engine(tmp_path, monkeypatch) -> Generator[Engine, None, None]:
    path = (tmp_path / "migrated.db").as_posix()
    engine = create_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", enable_foreign_keys)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    try:
        with monkeypatch.context() as patch:
            patch.setattr(session, "engine", engine)
            command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def test_engine() -> Generator[Engine, None, None]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    event.listen(engine, "connect", enable_foreign_keys)

    try:
        Base.metadata.create_all(bind=engine)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session(
    test_engine: Engine,
) -> Generator[Session, None, None]:
    with Session(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
    ) as session:
        yield session
