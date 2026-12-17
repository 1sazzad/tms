import pytest

from app.repositories import conversation as conversation_repo
from app.services import message
from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)


@pytest.fixture
def conversation_id(db_session):
    with db_session.begin():
        conversation = conversation_repo.create_conversation(
            db_session, channel="chat"
        )
        return conversation.id


def test_create_message(db_session, conversation_id):
    result = message.create_message(
        db_session,
        conversation_id=conversation_id,
        role="user",
        content="Hello",
    )

    assert result.id is not None
    assert result.content == "Hello"


@pytest.mark.parametrize("content", ["", "   "])
def test_empty_message(
    db_session, conversation_id, content
):
    with pytest.raises(ValidationError):
        message.create_message(
            db_session,
            conversation_id=conversation_id,
            role="user",
            content=content,
        )


def test_invalid_role(db_session, conversation_id):
    with pytest.raises(ValidationError):
        message.create_message(
            db_session,
            conversation_id=conversation_id,
            role="invalid",
            content="Hello",
        )


def test_missing_conversation(db_session):
    with pytest.raises(NotFoundError):
        message.create_message(
            db_session,
            conversation_id=999,
            role="user",
            content="Hello",
        )


def test_get_messages(db_session, conversation_id):
    for content in ("First", "Second"):
        message.create_message(
            db_session,
            conversation_id=conversation_id,
            role="user",
            content=content,
        )

    results = message.get_messages(
        db_session, conversation_id
    )

    assert [item.content for item in results] == [
        "First", "Second"
    ]


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_terminal_conversation(
    db_session, conversation_id, status
):
    with db_session.begin():
        conversation = conversation_repo.get_conversation(
            db_session, conversation_id
        )
        conversation_repo.finish_conversation(
            db_session, conversation, status=status
        )

    with pytest.raises(ConflictError):
        message.create_message(
            db_session,
            conversation_id=conversation_id,
            role="user",
            content="Hello",
        )

    assert message.get_messages(
        db_session, conversation_id
    ) == []


def test_get_missing_conversation(db_session):
    with pytest.raises(NotFoundError):
        message.get_messages(db_session, 999)