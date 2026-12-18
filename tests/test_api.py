import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_account
from app.db import session
from app.main import app
from app.models import Call, Conversation, Customer, Message
from app.repositories import conversation as conversation_repo
from app.schemas.call import CallResponse
from app.schemas.conversation import ConversationResponse
from app.schemas.customer import CustomerResponse
from app.schemas.message import MessageResponse
from app.services import call as call_service, customer
from app.services.exceptions import ServiceError


API = "/api/v1"


@pytest.fixture
def client(test_engine, monkeypatch, request):
    def reject_development_connection(*args, **kwargs):
        pytest.fail("API tests must use the isolated test engine")

    def override_get_db():
        with Session(test_engine, autoflush=False, expire_on_commit=False) as db:
            yield db

    monkeypatch.setattr(session.engine, "connect", reject_development_connection)
    monkeypatch.setitem(app.dependency_overrides, session.get_db, override_get_db)
    monkeypatch.setitem(app.dependency_overrides, get_account, lambda: "operator")
    raise_server_exceptions = getattr(request, "param", True)
    with TestClient(
        app, client=("127.0.0.1", 50000), raise_server_exceptions=raise_server_exceptions
    ) as test_client:
        yield test_client


def response_data(response, status, schema):
    assert response.status_code == status, response.text
    data = response.json()
    assert data.keys() == schema.model_fields.keys()
    schema.model_validate(data)
    return data


def create_call(client, db_session):
    owner = customer.create_customer(db_session, name="Voice customer")
    customer.set_voice_preferences(
        db_session, owner.id, voice_consent=True, voice_opt_out=False
    )
    voice = response_data(
        client.post(
            f"{API}/conversations", json={"channel": "voice", "customer_id": owner.id}
        ),
        201,
        ConversationResponse,
    )
    call = response_data(
        client.post(
            f"{API}/calls",
            json={"conversation_id": voice["id"], "direction": "incoming"},
        ),
        201,
        CallResponse,
    )
    assert call["conversation_id"] == voice["id"]
    assert call["direction"] == "incoming"
    assert call["status"] == "pending"
    return call


def test_customer_chat_and_message_workflow(client, db_session):
    customer_data = response_data(
        client.post(f"{API}/customers", json={"name": " Ada ", "phone": "  "}),
        201,
        CustomerResponse,
    )
    customer_id = customer_data["id"]
    assert customer_data["name"] == "Ada"
    assert customer_data["phone"] is None
    assert response_data(
        client.get(f"{API}/customers/{customer_id}"), 200, CustomerResponse
    ) == customer_data

    conversation = response_data(
        client.post(
            f"{API}/conversations", json={"channel": "chat", "customer_id": customer_id}
        ),
        201,
        ConversationResponse,
    )
    assert conversation["customer_id"] == customer_id
    assert conversation["channel"] == "chat"
    assert conversation["status"] == "active"
    path = f"{API}/conversations/{conversation['id']}"
    assert response_data(client.get(path), 200, ConversationResponse) == conversation

    messages = []
    for role, content in (("user", " Hello \n"), ("assistant", "Hi")):
        message = response_data(
            client.post(f"{path}/messages", json={"role": role, "content": content}),
            201,
            MessageResponse,
        )
        assert (message["conversation_id"], message["role"], message["content"]) == (
            conversation["id"], role, content
        )
        messages.append(message)

    finished = response_data(
        client.patch(f"{path}/finish", json={}), 200, ConversationResponse
    )
    assert finished["status"] == "completed"
    assert finished["ended_at"] is not None

    late = client.post(f"{path}/messages", json={"role": "user", "content": "Late"})
    assert late.status_code == 409
    assert late.json() == {"detail": "Conversation is not active"}
    history = client.get(f"{path}/messages")
    assert history.status_code == 200
    assert history.json() == messages

    assert db_session.get(Customer, customer_id).name == "Ada"
    assert db_session.get(Conversation, conversation["id"]).status == "completed"
    statement = (
        select(Message).where(Message.conversation_id == conversation["id"]).order_by(Message.id)
    )
    saved = db_session.scalars(statement).all()
    persisted = [MessageResponse.model_validate(item).model_dump(mode="json") for item in saved]
    assert persisted == messages


def test_call_lifecycle_and_conversation_sync(client, db_session):
    call = create_call(client, db_session)
    conversation_id = call["conversation_id"]
    path = f"{API}/calls/{conversation_id}"
    assert response_data(client.get(path), 200, CallResponse) == call

    duplicate = client.post(
        f"{API}/calls", json={"conversation_id": conversation_id, "direction": "outgoing"}
    )
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "Conversation already has a call"}

    invalid = client.patch(f"{path}/status", json={"status": "connected"})
    assert invalid.status_code == 409
    assert invalid.json() == {"detail": "Invalid call transition: pending -> connected"}
    assert response_data(client.get(path), 200, CallResponse) == call

    assert client.patch(f"{path}/status", json={"status": "ringing"}).status_code == 200
    bypass = client.patch(f"{path}/status", json={"status": "connected"})
    assert bypass.status_code == 409
    assert client.get(path).json()["started_at"] is None
    call_service.connect_call(db_session, conversation_id, accepted=True, media_ready=lambda: True)
    updated = response_data(
        client.patch(f"{path}/status", json={"status": "completed"}), 200, CallResponse
    )
    assert updated["status"] == "completed"

    assert updated["started_at"] is not None
    assert updated["ended_at"] is not None
    finished = response_data(
        client.get(f"{API}/conversations/{conversation_id}"), 200, ConversationResponse
    )
    assert finished["status"] == "completed"
    assert finished["ended_at"] is not None
    assert db_session.scalars(select(Call)).one().status == "completed"
    assert db_session.get(Conversation, conversation_id).status == "completed"


@pytest.mark.parametrize(
    "path,detail",
    [
        ("/customers/1", "Customer not found"),
        ("/conversations/1", "Conversation not found"),
        ("/conversations/1/messages", "Conversation not found"),
        ("/calls/1", "Call not found"),
    ],
)
def test_missing_resources_return_business_detail(client, path, detail):
    response = client.get(f"{API}{path}")
    assert response.status_code == 404
    assert response.json() == {"detail": detail}


def test_call_for_chat_returns_business_validation_detail(client):
    chat = response_data(
        client.post(f"{API}/conversations", json={"channel": "chat"}),
        201,
        ConversationResponse,
    )
    response = client.post(
        f"{API}/calls", json={"conversation_id": chat["id"], "direction": "incoming"}
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Call requires a voice conversation"}


@pytest.mark.parametrize(
    "method,path,payload,location",
    [
        ("GET", "/customers/0", None, ["path", "customer_id"]),
        ("PATCH", "/conversations/-1/finish", {}, ["path", "conversation_id"]),
        ("GET", "/calls/abc", None, ["path", "conversation_id"]),
        (
            "POST",
            "/calls",
            {"conversation_id": 0, "direction": "incoming"},
            ["body", "conversation_id"],
        ),
        ("POST", "/customers", {"unexpected": True}, ["body", "unexpected"]),
        ("POST", "/conversations", {"channel": "sms"}, ["body", "channel"]),
        (
            "POST",
            "/conversations/1/messages",
            {"role": "user", "content": " \t\n"},
            ["body", "content"],
        ),
        (
            "POST",
            "/conversations/1/messages",
            {"role": "user", "content": "hi", "conversation_id": 2},
            ["body", "conversation_id"],
        ),
        ("PATCH", "/calls/1/status", {}, ["body", "status"]),
    ],
)
def test_invalid_request_uses_native_validation(client, method, path, payload, location):
    response = client.request(method, f"{API}{path}", json=payload)
    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["detail"]] == [location]


@pytest.mark.parametrize(
    "method,path,payload,location",
    [
        ("GET", f"/customers/{2**63}", None, ["path", "customer_id"]),
        (
            "POST",
            "/calls",
            {"conversation_id": 2**63, "direction": "incoming"},
            ["body", "conversation_id"],
        ),
    ],
)
def test_oversized_ids_return_422(client, method, path, payload, location):
    response = client.request(method, f"{API}{path}", json=payload)
    assert response.status_code == 422
    error, = response.json()["detail"]
    assert error["loc"] == location
    assert error["type"] == "less_than_equal"


def test_malformed_json_uses_native_validation(client):
    response = client.post(
        f"{API}/customers", content="{", headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "json_invalid"


@pytest.mark.parametrize("client", [False], indirect=True)
@pytest.mark.parametrize("error", [ServiceError, RuntimeError])
def test_internal_errors_are_sanitized(client, monkeypatch, caplog, error):
    def fail(*args, **kwargs):
        raise error("sensitive-exception-text")

    monkeypatch.setattr(customer, "create_customer", fail)
    with caplog.at_level(logging.ERROR, logger="app.api.exception_handlers"):
        response = client.post(
            f"{API}/customers",
            params={"search": "sensitive-query-data"},
            json={"name": "sensitive-body-data"},
            headers={"Authorization": "Bearer sensitive-header-data"},
        )

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    records = [
        record for record in caplog.records if record.name == "app.api.exception_handlers"
    ]
    assert len(records) == 1
    assert error.__name__ in records[0].getMessage()
    assert records[0].exc_info is None
    for value in (
        "sensitive-exception-text",
        "sensitive-query-data",
        "sensitive-body-data",
        "sensitive-header-data",
    ):
        assert value not in caplog.text


@pytest.mark.parametrize("client", [False], indirect=True)
def test_failed_terminal_update_rolls_back_and_next_request_recovers(
    client, test_engine, db_session, monkeypatch
):
    call = create_call(client, db_session)
    conversation_id = call["conversation_id"]
    path = f"{API}/calls/{conversation_id}"
    assert client.patch(f"{path}/status", json={"status": "ringing"}).status_code == 200
    call_service.connect_call(db_session, conversation_id, accepted=True, media_ready=lambda: True)

    original_finish = conversation_repo.finish_conversation

    def fail_after_update(*args, **kwargs):
        original_finish(*args, **kwargs)
        raise RuntimeError("Injected after both records were flushed")

    with monkeypatch.context() as patch:
        patch.setattr(conversation_repo, "finish_conversation", fail_after_update)
        failed = client.patch(f"{path}/status", json={"status": "completed"})

    assert failed.status_code == 500
    assert failed.json() == {"detail": "Internal server error"}
    with Session(test_engine) as db:
        saved_call = db.get(Call, call["id"])
        saved_conversation = db.get(Conversation, conversation_id)
        assert (saved_call.status, saved_call.ended_at) == ("connected", None)
        assert (saved_conversation.status, saved_conversation.ended_at) == ("active", None)

    recovered = response_data(
        client.patch(f"{path}/status", json={"status": "completed"}), 200, CallResponse
    )
    assert recovered["status"] == "completed"
    with Session(test_engine) as db:
        assert db.get(Call, call["id"]).ended_at is not None
        saved_conversation = db.get(Conversation, conversation_id)
        assert saved_conversation.status == "completed"
        assert saved_conversation.ended_at is not None
