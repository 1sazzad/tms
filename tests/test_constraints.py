import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.repositories.conversation import create_conversation
from app.repositories.message import create_message
from app.repositories.call import create_call, update_call_status


def test_invalid_foreign_key(db_session: Session):
    with pytest.raises(IntegrityError):
        create_conversation(
            db_session,
            channel="chat",
            customer_id=999,
        )

    db_session.rollback()


def test_invalid_channel(db_session: Session):
    with pytest.raises(IntegrityError):
        create_conversation(
            db_session, channel="invalid"
        )

    db_session.rollback()


def test_invalid_message_role(db_session: Session):
    conversation = create_conversation(
        db_session, channel="chat"
    )

    with pytest.raises(IntegrityError):
        create_message(
            db_session,
            conversation_id=conversation.id,
            role="invalid",
            content="Test",
        )

    db_session.rollback()


def test_duplicate_call(db_session: Session):
    conversation = create_conversation(
        db_session, channel="voice"
    )

    create_call(
        db_session,
        conversation_id=conversation.id,
        direction="incoming",
    )

    with pytest.raises(IntegrityError):
        create_call(
            db_session,
            conversation_id=conversation.id,
            direction="outgoing",
        )

    db_session.rollback()


def test_invalid_call_direction(db_session: Session):
    conversation = create_conversation(
        db_session, channel="voice"
    )

    with pytest.raises(IntegrityError):
        create_call(
            db_session,
            conversation_id=conversation.id,
            direction="invalid",
        )

    db_session.rollback()


def test_invalid_call_status(db_session: Session):
    conversation = create_conversation(
        db_session, channel="voice"
    )

    call = create_call(
        db_session,
        conversation_id=conversation.id,
        direction="incoming",
    )

    with pytest.raises(IntegrityError):
        update_call_status(
            db_session, call, status="invalid"
        )

    db_session.rollback()