from sqlalchemy.orm import Session

from app.repositories.customer import (
    create_customer,
    get_customer,
)
from app.repositories.conversation import (
    create_conversation,
    get_conversation,
    finish_conversation,
)
from app.repositories.message import (
    create_message,
    get_messages,
)
from app.repositories.call import (
    create_call,
    get_call,
    update_call_status,
)


def test_customer_persistence(db_session: Session):
    customer = create_customer(
        db_session, name="Test Customer"
    )

    assert customer.id is not None
    assert get_customer(
        db_session, customer.id
    ).name == "Test Customer"


def test_conversation_lifecycle(db_session: Session):
    conversation = create_conversation(
        db_session, channel="chat"
    )

    assert conversation.status == "active"
    assert get_conversation(
        db_session, conversation.id
    ) is not None

    finish_conversation(db_session, conversation)

    assert conversation.status == "completed"
    assert conversation.ended_at is not None


def test_message_history(db_session: Session):
    conversation = create_conversation(
        db_session, channel="chat"
    )

    for role, content in [
        ("user", "Hello"),
        ("assistant", "Welcome"),
    ]:
        create_message(
            db_session,
            conversation_id=conversation.id,
            role=role,
            content=content,
        )

    messages = get_messages(
        db_session, conversation.id
    )

    assert len(messages) == 2
    assert [m.content for m in messages] == [
        "Hello", "Welcome"
    ]


def test_call_lifecycle(db_session: Session):
    conversation = create_conversation(
        db_session, channel="voice"
    )

    call = create_call(
        db_session,
        conversation_id=conversation.id,
        direction="incoming",
    )

    assert call.status == "pending"

    update_call_status(
        db_session, call, status="connected"
    )
    assert call.started_at is not None

    update_call_status(
        db_session, call, status="completed"
    )

    assert call.status == "completed"
    assert call.ended_at >= call.started_at
    assert get_call(
        db_session, conversation.id
    ).id == call.id