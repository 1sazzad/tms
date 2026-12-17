import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.repositories.customer import (
    create_customer,
    get_customer,
)
from app.repositories.conversation import (
    create_conversation,
    get_conversation,
)
from app.repositories.message import create_message


def test_commit_persistence(test_engine: Engine):
    with Session(test_engine) as db:
        customer = create_customer(
            db, name="Persistent Customer"
        )
        customer_id = customer.id
        db.commit()

    with Session(test_engine) as db:
        customer = get_customer(db, customer_id)

        assert customer is not None
        assert customer.name == "Persistent Customer"


def test_transaction_rollback(db_session: Session):
    customer = create_customer(
        db_session, name="Temporary Customer"
    )
    customer_id = customer.id

    db_session.rollback()

    assert get_customer(
        db_session, customer_id
    ) is None


def test_transaction_atomicity(db_session: Session):
    customer = create_customer(
        db_session, name="Atomic Customer"
    )
    customer_id = customer.id

    conversation = create_conversation(
        db_session,
        channel="chat",
        customer_id=customer_id,
    )
    conversation_id = conversation.id

    with pytest.raises(IntegrityError):
        create_message(
            db_session,
            conversation_id=conversation_id,
            role="invalid",
            content="Test",
        )

    db_session.rollback()

    assert get_customer(
        db_session, customer_id
    ) is None

    assert get_conversation(
        db_session, conversation_id
    ) is None