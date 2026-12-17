import pytest

from app.repositories import call as call_repo
from app.services import conversation, customer
from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)


@pytest.mark.parametrize("channel", ["chat", "voice"])
def test_create_conversation(db_session, channel):
    result = conversation.create_conversation(
        db_session, channel=channel
    )

    assert result.id is not None
    assert result.channel == channel
    assert result.status == "active"
    assert result.ended_at is None


def test_customer_association(db_session):
    created = customer.create_customer(
        db_session, name="Test Customer"
    )

    result = conversation.create_conversation(
        db_session,
        channel="chat",
        customer_id=created.id,
    )

    assert result.customer_id == created.id


def test_invalid_channel(db_session):
    with pytest.raises(ValidationError):
        conversation.create_conversation(
            db_session, channel="invalid"
        )


def test_missing_customer(db_session):
    with pytest.raises(NotFoundError):
        conversation.create_conversation(
            db_session,
            channel="chat",
            customer_id=999,
        )


def test_get_conversation(db_session):
    created = conversation.create_conversation(
        db_session, channel="chat"
    )

    result = conversation.get_conversation(
        db_session, created.id
    )

    assert result.id == created.id


def test_missing_conversation(db_session):
    with pytest.raises(NotFoundError):
        conversation.get_conversation(db_session, 999)


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_finish_conversation(db_session, status):
    created = conversation.create_conversation(
        db_session, channel="chat"
    )

    result = conversation.finish_conversation(
        db_session, created.id, status=status
    )

    assert result.status == status
    assert result.ended_at is not None


def test_invalid_terminal_status(db_session):
    created = conversation.create_conversation(
        db_session, channel="chat"
    )

    with pytest.raises(ValidationError):
        conversation.finish_conversation(
            db_session, created.id, status="active"
        )

    assert created.status == "active"


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_repeated_termination(db_session, status):
    created = conversation.create_conversation(
        db_session, channel="chat"
    )

    conversation.finish_conversation(
        db_session, created.id, status=status
    )

    with pytest.raises(ConflictError):
        conversation.finish_conversation(
            db_session, created.id
        )


@pytest.mark.parametrize(
    "status", ["pending", "ringing", "connected"]
)
def test_ongoing_call_blocks_termination(db_session, status):
    created = conversation.create_conversation(
        db_session, channel="voice"
    )

    with db_session.begin():
        call = call_repo.create_call(
            db_session,
            conversation_id=created.id,
            direction="incoming",
        )

        call_repo.update_call_status(
            db_session, call, status=status
        )

    with pytest.raises(ConflictError):
        conversation.finish_conversation(
            db_session, created.id
        )


def test_finish_missing_conversation(db_session):
    with pytest.raises(NotFoundError):
        conversation.finish_conversation(db_session, 999)