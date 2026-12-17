from datetime import datetime

import pytest
from pydantic import TypeAdapter, ValidationError

from app.models import Call, Conversation, Customer, Message
from app.schemas.base import PositiveID
from app.schemas.call import CallCreate, CallResponse, CallStatusUpdate
from app.schemas.conversation import (
    ConversationCreate,
    ConversationFinish,
    ConversationResponse,
)
from app.schemas.customer import CustomerCreate, CustomerResponse
from app.schemas.message import MessageCreate, MessageResponse


@pytest.mark.parametrize("field,limit", [("name", 150), ("phone", 20), ("email", 254)])
def test_customer_length_is_checked_after_trimming(field, limit):
    value = " " + "x" * limit + "\t"
    assert getattr(CustomerCreate(**{field: value}), field) == value

    with pytest.raises(ValidationError, match=field):
        CustomerCreate(**{field: value + "x"})


def test_request_defaults_and_whitespace_preservation():
    assert CustomerCreate().model_dump() == dict(name=None, phone=None, email=None)
    assert CustomerCreate(name=" " * 200).name == " " * 200
    assert ConversationCreate(channel="chat").customer_id is None
    assert ConversationFinish().status == "completed"
    message = MessageCreate(conversation_id=1, role="user", content=" hi\n")
    assert message.content == " hi\n"


@pytest.mark.parametrize("invalid_id", [0, -1, True, 1.5, "1"])
@pytest.mark.parametrize(
    "schema,field,data",
    [
        (ConversationCreate, "customer_id", {"channel": "voice"}),
        (MessageCreate, "conversation_id", {"role": "system", "content": "hi"}),
        (CallCreate, "conversation_id", {"direction": "incoming"}),
    ],
)
def test_request_ids_are_positive_integers(schema, field, data, invalid_id):
    with pytest.raises(ValidationError, match=field):
        schema(**data, **{field: invalid_id})


def test_request_id_sqlite_upper_bound():
    adapter = TypeAdapter(PositiveID)
    assert adapter.validate_python(2**63 - 1) == 2**63 - 1

    with pytest.raises(ValidationError, match="less_than_equal"):
        adapter.validate_python(2**63)


@pytest.mark.parametrize("content", ["", " \t\n", "\u2003"])
def test_message_rejects_blank_content(content):
    with pytest.raises(ValidationError, match="content"):
        MessageCreate(conversation_id=1, role="assistant", content=content)


@pytest.mark.parametrize(
    "schema,data",
    [
        (CustomerCreate, {}),
        (ConversationCreate, {"channel": "voice"}),
        (ConversationFinish, {"status": "failed"}),
        (MessageCreate, {"conversation_id": 1, "role": "system", "content": "hi"}),
        (CallCreate, {"conversation_id": 1, "direction": "outgoing"}),
        (CallStatusUpdate, {"status": "ringing"}),
    ],
)
def test_request_rejects_unknown_fields(schema, data):
    with pytest.raises(ValidationError, match="extra_forbidden"):
        schema(**data, unexpected=True)


@pytest.mark.parametrize(
    "schema,data,field",
    [
        (ConversationCreate, {"channel": "sms"}, "channel"),
        (ConversationFinish, {"status": "active"}, "status"),
        (
            MessageCreate,
            {"conversation_id": 1, "role": "agent", "content": "hi"},
            "role",
        ),
        (CallCreate, {"conversation_id": 1, "direction": "inbound"}, "direction"),
        (CallStatusUpdate, {"status": "active"}, "status"),
    ],
)
def test_request_rejects_unsupported_values(schema, data, field):
    with pytest.raises(ValidationError, match=field):
        schema(**data)


@pytest.mark.parametrize(
    "model,schema,fields",
    [
        (
            Customer,
            CustomerResponse,
            dict(name=None, phone=None, email=None, updated_at=datetime(2026, 1, 2)),
        ),
        (
            Conversation,
            ConversationResponse,
            dict(customer_id=None, channel="voice", status="active", ended_at=None),
        ),
        (
            Message,
            MessageResponse,
            dict(conversation_id=1, role="user", content=" hi "),
        ),
        (
            Call,
            CallResponse,
            dict(
                conversation_id=1,
                direction="incoming",
                status="pending",
                started_at=None,
                ended_at=None,
            ),
        ),
    ],
)
def test_response_validates_orm_attributes(model, schema, fields):
    data = dict(id=1, created_at=datetime(2026, 1, 1), **fields)

    assert schema.model_validate(model(**data)).model_dump() == data
