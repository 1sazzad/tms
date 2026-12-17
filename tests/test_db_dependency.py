from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from app.db import session


@pytest.mark.parametrize("raises", [False, True])
def test_get_db_closes_session_without_owning_transactions(monkeypatch, raises):
    db = Session()
    close = Mock(wraps=db.close)
    begin = Mock(wraps=db.begin)
    commit = Mock(wraps=db.commit)
    rollback = Mock(wraps=db.rollback)
    monkeypatch.setattr(db, "close", close)
    monkeypatch.setattr(db, "begin", begin)
    monkeypatch.setattr(db, "commit", commit)
    monkeypatch.setattr(db, "rollback", rollback)
    factory = Mock(return_value=db)
    monkeypatch.setattr(session, "SessionLocal", factory)

    dependency = session.get_db()
    assert next(dependency) is db
    close.assert_not_called()

    if raises:
        with pytest.raises(RuntimeError, match="request failed"):
            dependency.throw(RuntimeError("request failed"))
    else:
        with pytest.raises(StopIteration):
            next(dependency)

    factory.assert_called_once_with()
    close.assert_called_once_with()
    begin.assert_not_called()
    commit.assert_not_called()
    rollback.assert_not_called()
