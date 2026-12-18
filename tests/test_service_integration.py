import pytest

from app.repositories import conversation as conversation_repo
from sqlalchemy.orm import Session

from app.services import call, conversation, customer, message
from app.services.exceptions import ConflictError


def connect_accepted_voice_call(db, conversation_id, customer_id):
    customer.set_voice_preferences(db, customer_id, voice_consent=True, voice_opt_out=False)
    call.create_call(db, conversation_id=conversation_id, direction="incoming")
    call.update_call_status(db, conversation_id, status="ringing")
    call.connect_call(db, conversation_id, accepted=True, media_ready=lambda: True)


def test_call_termination_atomic_rollback(
    db_session, monkeypatch
):
    owner = customer.create_customer(db_session, name="Voice customer")
    created = conversation.create_conversation(
        db_session, channel="voice", customer_id=owner.id
    )
    conversation_id = created.id

    connect_accepted_voice_call(db_session, conversation_id, owner.id)

    original_finish = conversation_repo.finish_conversation

    def fail_after_update(*args, **kwargs):
        original_finish(*args, **kwargs)
        raise RuntimeError("Injected transaction failure")

    with monkeypatch.context() as patch:
        patch.setattr(
            conversation_repo,
            "finish_conversation",
            fail_after_update,
        )

        with pytest.raises(
            RuntimeError,
            match="Injected transaction failure",
        ):
            call.update_call_status(
                db_session,
                conversation_id,
                status="completed",
            )

    assert not db_session.in_transaction()

    persisted_call = call.get_call(
        db_session, conversation_id
    )
    persisted_conversation = conversation.get_conversation(
        db_session, conversation_id
    )

    assert persisted_call.status == "connected"
    assert persisted_call.started_at is not None
    assert persisted_call.ended_at is None

    assert persisted_conversation.status == "active"
    assert persisted_conversation.ended_at is None

    # Verify successful recovery after rollback.
    result = call.update_call_status(
        db_session,
        conversation_id,
        status="completed",
    )

    assert result.status == "completed"
    assert result.ended_at is not None

    associated = conversation.get_conversation(
        db_session, conversation_id
    )

    assert associated.status == "completed"
    assert associated.ended_at is not None

@pytest.mark.parametrize("channel", ["chat", "voice"])
def test_complete_conversation_workflow(test_engine, channel):
    with Session(
        test_engine, expire_on_commit=False
    ) as db:
        created_customer = customer.create_customer(
            db, name="Test Customer"
        )

        created_conversation = conversation.create_conversation(
            db,
            channel=channel,
            customer_id=created_customer.id,
        )

        customer_id = created_customer.id
        conversation_id = created_conversation.id

        if channel == "voice":
            connect_accepted_voice_call(db, conversation_id, customer_id)

        for role, content in (
            ("user", "Hello"),
            ("assistant", "How can I help?"),
        ):
            message.create_message(
                db,
                conversation_id=conversation_id,
                role=role,
                content=content,
            )

        if channel == "voice":
            call.update_call_status(
                db, conversation_id, status="completed"
            )
        else:
            conversation.finish_conversation(
                db, conversation_id
            )

    # Verify committed data using an independent session.
    with Session(
        test_engine, expire_on_commit=False
    ) as db:
        saved_customer = customer.get_customer(
            db, customer_id
        )

        saved_conversation = conversation.get_conversation(
            db, conversation_id
        )

        history = message.get_messages(
            db, conversation_id
        )

        assert saved_customer.name == "Test Customer"
        assert saved_conversation.customer_id == customer_id
        assert saved_conversation.channel == channel
        assert saved_conversation.status == "completed"
        assert saved_conversation.ended_at is not None

        assert [
            (item.role, item.content) for item in history
        ] == [
            ("user", "Hello"),
            ("assistant", "How can I help?"),
        ]

        if channel == "voice":
            saved_call = call.get_call(db, conversation_id)

            assert saved_call.status == "completed"
            assert saved_call.started_at is not None
            assert saved_call.ended_at is not None

        with pytest.raises(ConflictError):
            message.create_message(
                db,
                conversation_id=conversation_id,
                role="user",
                content="Late message",
            )

        assert len(
            message.get_messages(db, conversation_id)
        ) == 2
