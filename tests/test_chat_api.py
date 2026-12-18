import asyncio
from functools import partial
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.ai.exceptions import (
    LLMAuthenticationError,
    LLMBusyError,
    LLMConfigurationError,
    LLMContextLimitError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from app.ai.orchestrator import AIOrchestrator
from app.ai.providers.ollama import OllamaProvider
from app.ai.types import LLMMessage, LLMResponse
from app.api import dependencies
from app.api.dependencies import get_ai_service
from app.core.config import Settings, settings
from app.main import app
from app.repositories import knowledge as knowledge_repo
from app.services import conversation, message
from app.services.ai import AIService
from app.services.exceptions import ValidationError


PEER = ("127.0.0.1", 50000)
PRIVATE = "private submitted text"
GREETING = "Hello!"
REPLY = "Assistant reply"


def chat_url(conversation_id):
    return f"/api/v1/conversations/{conversation_id}/chat"


@pytest.fixture(autouse=True)
def authenticate_operator(monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, dependencies.get_account, lambda: "operator")


@pytest.fixture
def chat_setup(migrated_engine, monkeypatch):
    sessions = sessionmaker(migrated_engine, expire_on_commit=False)
    with sessions() as db:
        conversation_id = conversation.create_conversation(db, channel="chat").id
    config = Settings(
        _env_file=None,
        AI_CLOUD_ENABLED=False,
        AI_MAX_CONTEXT_TOKENS=4096,
        OLLAMA_MAX_OUTPUT_TOKENS=64,
    )
    provider = Mock(generate=AsyncMock(return_value=LLMResponse(REPLY)))
    cloud = Mock(generate=AsyncMock(side_effect=AssertionError("Cloud provider called")))
    orchestrator = AIOrchestrator(config, gemini=cloud, ollama=provider)
    service = AIService(orchestrator, config=config, session_factory=sessions)
    generate_reply = AsyncMock(wraps=service.generate_reply)
    monkeypatch.setattr(service, "generate_reply", generate_reply)
    monkeypatch.setitem(app.dependency_overrides, get_ai_service, lambda: service)
    return sessions, conversation_id, provider, generate_reply


def stored_messages(sessions, conversation_id):
    with sessions() as db:
        return [(row.id, row.role, row.content) for row in message.get_messages(db, conversation_id)]


def test_chat_returns_saved_turn_without_forwarding_conversation_history(chat_setup):
    sessions, conversation_id, provider, generate_reply = chat_setup
    with sessions() as db:
        for role, content in (
            ("user", "Previous question"),
            ("assistant", "Previous reply"),
            ("system", "Stored instructions"),
        ):
            message.create_message(db, conversation_id=conversation_id, role=role, content=content)
        other_id = conversation.create_conversation(db, channel="chat").id
        message.create_message(db, conversation_id=other_id, role="user", content="Other history")

    with TestClient(app, client=PEER) as client:
        result = client.post(chat_url(conversation_id), json={"content": GREETING})

    assert result.status_code == 201
    user, assistant = stored_messages(sessions, conversation_id)[-2:]
    assert user[1:] == ("user", GREETING)
    assert assistant[1:] == ("assistant", REPLY)
    assert result.json() == {
        "conversation_id": conversation_id,
        "user_message_id": user[0],
        "assistant_message_id": assistant[0],
        "content": REPLY,
    }
    generate_reply.assert_awaited_once()
    passed_id, payload = generate_reply.await_args.args
    assert passed_id == conversation_id
    assert payload.model_dump() == {"role": "user", "content": GREETING}
    provider.generate.assert_awaited_once()
    request, = provider.generate.await_args.args
    assert request.messages[0].role == "system"
    assert request.messages[1:] == (LLMMessage("user", GREETING),)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"content": None},
        {"content": 7},
        {"content": ""},
        {"content": " \t\n"},
        {"content": PRIVATE, "role": "assistant"},
        {"content": PRIVATE, PRIVATE: PRIVATE},
        {"content": "x" * (settings.AI_MAX_CONTEXT_TOKENS + 1)},
        {"content": "\u09ac" * (settings.AI_MAX_CONTEXT_TOKENS // 3 + 1)},
    ],
)
def test_invalid_chat_body_is_sanitized(chat_setup, body):
    sessions, conversation_id, provider, service = chat_setup
    with TestClient(app, client=PEER) as client:
        result = client.post(chat_url(conversation_id), json=body)

    assert result.status_code == 422
    assert result.json() == {"detail": "Invalid chat request"}
    service.assert_not_called()
    provider.generate.assert_not_called()
    assert stored_messages(sessions, conversation_id) == []


def test_malformed_body_and_path_are_sanitized(chat_setup):
    _, conversation_id, _, service = chat_setup
    with TestClient(app, client=PEER) as client:
        for body in (f'{{"{PRIVATE}":', b'{"content":"\xff"}', b'{"content":"\\ud800"}'):
            result = client.post(
                chat_url(conversation_id), content=body, headers={"Content-Type": "application/json"}
            )
            assert result.status_code == 422
            assert result.json() == {"detail": "Invalid chat request"}
        for invalid_id in (0, 2**63, "private"):
            result = client.post(chat_url(invalid_id), json={"content": PRIVATE})
            assert result.status_code == 422
            assert result.json() == {"detail": "Invalid chat request"}
    service.assert_not_called()


@pytest.mark.parametrize(
    ("error", "code", "detail"),
    [
        (LLMBusyError, 409, "Conversation conflict or AI busy"),
        (LLMContextLimitError, 422, "Inference context limit exceeded"),
        (LLMInvalidResponseError, 502, "Invalid inference response"),
        (LLMUnavailableError, 503, "Inference temporarily unavailable"),
        (LLMRateLimitError, 503, "Inference temporarily unavailable"),
        (LLMTimeoutError, 504, "Inference timed out"),
        (LLMAuthenticationError, 500, "Internal server error"),
        (LLMConfigurationError, 500, "Internal server error"),
        (RuntimeError, 500, "Internal server error"),
    ],
)
def test_inference_errors_are_sanitized_and_keep_user_message(
    chat_setup, caplog, error, code, detail
):
    sessions, conversation_id, provider, _ = chat_setup
    provider.generate.side_effect = error(f"secret credentials and {PRIVATE}")
    with TestClient(app, client=PEER) as client:
        result = client.post(chat_url(conversation_id), json={"content": GREETING})

    assert result.status_code == code
    assert result.json() == {"detail": detail}
    assert "secret credentials" not in caplog.text
    assert PRIVATE not in caplog.text
    provider.generate.assert_awaited_once()
    assert [(role, content) for _, role, content in stored_messages(sessions, conversation_id)] == [
        ("user", GREETING)
    ]


@pytest.mark.parametrize(
    ("failed_path", "failure", "code", "detail", "category"),
    [
        ("/api/status", "connect", 503, "Inference temporarily unavailable", "unavailable"),
        ("/api/show", "timeout", 504, "Inference timed out", "timeout"),
        ("/api/status", "cloud", 500, "Internal server error", "configuration"),
        ("/api/show", "malformed", 502, "Invalid inference response", "invalid_response"),
        ("/api/chat", "malformed", 502, "Invalid inference response", None),
    ],
)
def test_ollama_preflight_failures_map_to_sanitized_http_responses(
    chat_setup, monkeypatch, caplog, failed_path, failure, code, detail, category
):
    sessions, conversation_id, _, _ = chat_setup
    paths = []
    private_data = f"synthetic-secret {PRIVATE} retrieved-private-evidence"

    def respond(request):
        path = request.url.path
        paths.append(path)
        if path == failed_path:
            if failure == "connect":
                raise httpx.ConnectError(private_data, request=request)
            if failure == "timeout":
                raise httpx.ReadTimeout(private_data, request=request)
            if failure == "cloud":
                return httpx.Response(200, json={
                    "cloud": {"disabled": True, "source": "ui"}, "detail": private_data
                })
            return httpx.Response(200, content=private_data.encode())
        if path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": True, "source": "env"}})
        if path == "/api/show":
            return httpx.Response(200, json={"model_info": {}})
        pytest.fail("Failed security preflight must not dispatch an inference request")

    config = Settings(_env_file=None, AI_CLOUD_ENABLED=False)
    cloud = Mock(generate=AsyncMock(side_effect=AssertionError("Cloud provider called")))
    ollama = OllamaProvider(config, transport=httpx.MockTransport(respond))
    service = AIService(
        AIOrchestrator(config, gemini=cloud, ollama=ollama),
        session_factory=sessions, config=config,
    )
    monkeypatch.setitem(app.dependency_overrides, get_ai_service, lambda: service)

    with TestClient(app, client=PEER) as client:
        result = client.post(chat_url(conversation_id), json={"content": GREETING})

    assert result.status_code == code
    assert result.json() == {"detail": detail}
    allowed_paths = ["/api/status", "/api/show", "/api/chat"]
    assert paths == allowed_paths[:allowed_paths.index(failed_path) + 1]
    if category is not None:
        assert f"stage=security_preflight category={category}" in caplog.text
    assert "Unhandled LLMConfigurationError" not in caplog.text
    for value in ("synthetic-secret", PRIVATE, "retrieved-private-evidence"):
        assert value not in caplog.text
    cloud.generate.assert_not_called()
    assert [(role, content) for _, role, content in stored_messages(sessions, conversation_id)] == [
        ("user", GREETING)
    ]


def test_default_dependency_builds_service_with_configured_providers(migrated_engine, monkeypatch):
    sessions = sessionmaker(migrated_engine)
    with sessions() as db:
        conversation_id = conversation.create_conversation(db, channel="chat").id
    config = Settings(_env_file=None, AI_CLOUD_ENABLED=False)
    ollama = Mock(generate=AsyncMock(return_value=LLMResponse(REPLY)))
    gemini = Mock(generate=AsyncMock())
    monkeypatch.setattr(dependencies, "settings", config)
    monkeypatch.setattr(dependencies, "OllamaProvider", Mock(return_value=ollama))
    monkeypatch.setattr(dependencies, "GeminiProvider", Mock(return_value=gemini))
    monkeypatch.setattr(
        dependencies, "AIService", partial(AIService, session_factory=sessions, config=config)
    )

    with TestClient(app, client=PEER) as client:
        result = client.post(chat_url(conversation_id), json={"content": GREETING})

    assert result.status_code == 201
    assert result.json()["content"] == REPLY
    dependencies.OllamaProvider.assert_called_once_with(config)
    dependencies.GeminiProvider.assert_called_once_with(config)
    ollama.generate.assert_awaited_once()
    gemini.generate.assert_not_called()


def test_history_context_limit_preserves_user_message_without_inference(chat_setup):
    sessions, conversation_id, provider, _ = chat_setup
    with sessions() as db:
        message.create_message(
            db, conversation_id=conversation_id, role="user", content="x" * 4097
        )

    with TestClient(app, client=PEER) as client:
        result = client.post(chat_url(conversation_id), json={"content": PRIVATE})

    assert result.status_code == 422
    assert result.json() == {"detail": "Inference context limit exceeded"}
    provider.generate.assert_not_called()
    assert stored_messages(sessions, conversation_id)[-1][1:] == ("user", PRIVATE)


def test_retrieval_failure_is_sanitized_and_keeps_only_user_message(chat_setup, monkeypatch, caplog):
    sessions, conversation_id, provider, _ = chat_setup

    def fail(_db, **_options):
        raise SQLAlchemyError(f"private evidence and {PRIVATE}")

    with monkeypatch.context() as patch:
        patch.setattr(knowledge_repo, "search_chunks", fail)
        with TestClient(app, client=PEER) as client:
            result = client.post(chat_url(conversation_id), json={"content": PRIVATE})

    assert result.status_code == 500
    assert result.json() == {"detail": "Internal server error"}
    assert "private evidence" not in caplog.text
    assert PRIVATE not in caplog.text
    provider.generate.assert_not_called()
    assert [(role, content) for _, role, content in stored_messages(sessions, conversation_id)] == [
        ("user", PRIVATE)
    ]

    with TestClient(app, client=PEER) as client:
        retry = client.post(chat_url(conversation_id), json={"content": GREETING})
    assert retry.status_code == 201
    provider.generate.assert_awaited_once()


def test_service_validation_error_is_sanitized(chat_setup):
    _, conversation_id, provider, service = chat_setup
    service.side_effect = ValidationError(PRIVATE)
    with TestClient(app, client=PEER) as client:
        result = client.post(chat_url(conversation_id), json={"content": PRIVATE})
    assert result.status_code == 422
    assert result.json() == {"detail": "Invalid chat request"}
    provider.generate.assert_not_called()


def test_missing_and_inactive_conversations_do_not_write_or_infer(chat_setup):
    sessions, conversation_id, provider, _ = chat_setup
    with sessions() as db:
        conversation.finish_conversation(db, conversation_id)
    with TestClient(app, client=PEER) as client:
        missing = client.post(chat_url(conversation_id + 1), json={"content": PRIVATE})
        inactive = client.post(chat_url(conversation_id), json={"content": PRIVATE})

    assert missing.status_code == 404
    assert missing.json() == {"detail": "Conversation not found"}
    assert inactive.status_code == 409
    assert inactive.json() == {"detail": "Conversation conflict or AI busy"}
    provider.generate.assert_not_called()
    assert stored_messages(sessions, conversation_id) == []


def test_concurrent_chat_rejects_second_turn_before_writing(chat_setup):
    sessions, conversation_id, provider, _ = chat_setup

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def reply(_request):
            entered.set()
            await release.wait()
            return LLMResponse(REPLY)

        provider.generate.side_effect = reply
        transport = httpx.ASGITransport(app=app, client=PEER)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = asyncio.create_task(
                client.post(chat_url(conversation_id), json={"content": GREETING})
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                second = await asyncio.wait_for(
                    client.post(chat_url(conversation_id), json={"content": "Second question"}),
                    timeout=5,
                )
                assert second.status_code == 409
            finally:
                release.set()
                assert (await asyncio.wait_for(first, timeout=5)).status_code == 201

    asyncio.run(scenario())
    provider.generate.assert_awaited_once()
    assert [content for _, _, content in stored_messages(sessions, conversation_id)] == [GREETING, REPLY]


def test_conversation_closed_during_inference_discards_reply(chat_setup):
    sessions, conversation_id, provider, _ = chat_setup

    def finish():
        with sessions() as db:
            conversation.finish_conversation(db, conversation_id)

    async def reply(_request):
        await asyncio.to_thread(finish)
        return LLMResponse(REPLY)

    provider.generate.side_effect = reply
    with TestClient(app, client=PEER) as client:
        result = client.post(chat_url(conversation_id), json={"content": GREETING})
    assert result.status_code == 409
    assert [content for _, _, content in stored_messages(sessions, conversation_id)] == [GREETING]


def test_non_loopback_cannot_chat_with_spoofed_headers(chat_setup):
    sessions, conversation_id, provider, service = chat_setup
    with TestClient(app, client=("203.0.113.8", 50000)) as client:
        result = client.post(
            chat_url(conversation_id),
            json={"content": PRIVATE},
            headers={"Forwarded": "for=127.0.0.1", "X-Forwarded-For": "127.0.0.1"},
        )
    assert result.status_code == 403
    assert result.json() == {"detail": "Forbidden"}
    service.assert_not_called()
    provider.generate.assert_not_called()
    assert stored_messages(sessions, conversation_id) == []
