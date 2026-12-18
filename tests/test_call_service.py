import pytest

from app.services import call, conversation, customer
from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)


@pytest.fixture
def voice_id(db_session):
    owner = customer.create_customer(db_session, name="Voice customer")
    customer.set_voice_preferences(
        db_session, owner.id, voice_consent=True, voice_opt_out=False
    )
    result = conversation.create_conversation(
        db_session, channel="voice", customer_id=owner.id
    )
    return result.id


@pytest.fixture
def call_conversation_id(db_session, voice_id):
    call.create_call(
        db_session,
        conversation_id=voice_id,
        direction="incoming",
    )
    return voice_id


@pytest.mark.parametrize("direction", ["incoming", "outgoing"])
def test_create_call(db_session, voice_id, direction):
    result = call.create_call(
        db_session,
        conversation_id=voice_id,
        direction=direction,
    )

    assert result.id is not None
    assert result.status == "pending"
    assert result.direction == direction
    assert result.started_at is None
    assert result.ended_at is None


def test_invalid_direction(db_session, voice_id):
    with pytest.raises(ValidationError):
        call.create_call(
            db_session,
            conversation_id=voice_id,
            direction="invalid",
        )


def test_missing_conversation(db_session):
    with pytest.raises(NotFoundError):
        call.create_call(
            db_session,
            conversation_id=999,
            direction="incoming",
        )


def test_chat_association_rejected(db_session):
    created = conversation.create_conversation(
        db_session, channel="chat"
    )

    with pytest.raises(ValidationError):
        call.create_call(
            db_session,
            conversation_id=created.id,
            direction="incoming",
        )


def test_inactive_conversation(db_session, voice_id):
    conversation.finish_conversation(db_session, voice_id)

    with pytest.raises(ConflictError):
        call.create_call(
            db_session,
            conversation_id=voice_id,
            direction="incoming",
        )


def test_legacy_voice_conversation_without_customer_cannot_dispatch_or_connect(db_session):
    conversation_id = conversation.create_conversation(db_session, channel="voice").id
    with pytest.raises(ConflictError, match="voice permission"):
        call.create_call(db_session, conversation_id=conversation_id, direction="outgoing")

    call.create_call(db_session, conversation_id=conversation_id, direction="incoming")
    call.update_call_status(db_session, conversation_id, status="ringing")
    with pytest.raises(ConflictError, match="voice permission"):
        call.connect_call(db_session, conversation_id, accepted=True, media_ready=lambda: True)


def test_duplicate_call(db_session, call_conversation_id):
    with pytest.raises(ConflictError):
        call.create_call(
            db_session,
            conversation_id=call_conversation_id,
            direction="outgoing",
        )


def test_get_call(db_session, call_conversation_id):
    result = call.get_call(db_session, call_conversation_id)

    assert result.conversation_id == call_conversation_id


def test_missing_call(db_session):
    with pytest.raises(NotFoundError):
        call.get_call(db_session, 999)


def test_invalid_status(db_session, call_conversation_id):
    with pytest.raises(ValidationError):
        call.update_call_status(
            db_session, call_conversation_id, status="invalid"
        )


def test_invalid_transition(db_session, call_conversation_id):
    with pytest.raises(ConflictError):
        call.update_call_status(
            db_session, call_conversation_id, status="connected"
        )


@pytest.mark.parametrize(
    "transitions,expected_status",
    [
        (["ringing", "connected", "completed"], "completed"),
        (["cancelled"], "completed"),
        (["ringing", "missed"], "completed"),
        (["failed"], "failed"),
        (["ringing", "failed"], "failed"),
        (["ringing", "connected", "failed"], "failed"),
    ],
)
def test_terminal_lifecycle(
    db_session, call_conversation_id, transitions, expected_status
):
    for status in transitions:
        result = transition(db_session, call_conversation_id, status)

    associated = conversation.get_conversation(
        db_session, call_conversation_id
    )

    assert result.status == transitions[-1]
    assert result.ended_at is not None
    assert associated.status == expected_status
    assert associated.ended_at is not None

    if "connected" in transitions:
        assert result.started_at is not None
    else:
        assert result.started_at is None


def test_terminal_transition_rejected(db_session, call_conversation_id):
    call.update_call_status(
        db_session, call_conversation_id, status="cancelled"
    )

    with pytest.raises(ConflictError):
        call.update_call_status(
            db_session, call_conversation_id, status="ringing"
        )


_STATES = (
    "pending",
    "ringing",
    "connected",
    "completed",
    "failed",
    "cancelled",
    "missed",
)

_VALID_TRANSITIONS = {
    ("pending", "ringing"),
    ("pending", "cancelled"),
    ("pending", "failed"),
    ("ringing", "connected"),
    ("ringing", "cancelled"),
    ("ringing", "missed"),
    ("ringing", "failed"),
    ("connected", "completed"),
    ("connected", "failed"),
}

_STATE_PATHS = {
    "pending": (),
    "ringing": ("ringing",),
    "connected": ("ringing", "connected"),
    "completed": ("ringing", "connected", "completed"),
    "failed": ("failed",),
    "cancelled": ("cancelled",),
    "missed": ("ringing", "missed"),
}


def transition(db, conversation_id, status):
    if status == "connected":
        return call.connect_call(db, conversation_id, accepted=True, media_ready=lambda: True)
    return call.update_call_status(db, conversation_id, status=status)


@pytest.mark.parametrize("source", _STATES)
@pytest.mark.parametrize("target", _STATES)
def test_call_transition_matrix(
    db_session, call_conversation_id, source, target
):
    for status in _STATE_PATHS[source]:
        transition(db_session, call_conversation_id, status)

    if (source, target) in _VALID_TRANSITIONS:
        result = transition(db_session, call_conversation_id, target)

        assert result.status == target

    else:
        with pytest.raises(ConflictError):
            call.update_call_status(
                db_session, call_conversation_id, status=target
            )

        result = call.get_call(db_session, call_conversation_id)

        assert result.status == source
        assert not db_session.in_transaction()
