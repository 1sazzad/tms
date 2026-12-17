import asyncio
import inspect
import json
import logging

import httpx
import pytest
from pydantic import ValidationError

from app.ai.exceptions import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from app.ai.providers import LLMProvider
from app.ai.providers.ollama import OllamaProvider
from app.ai.types import LLMMessage, LLMRequest, LLMResponse
from app.core.config import Settings

PROMPT = "synthetic-private-prompt"
REPLY = "synthetic-private-response"
KEY = "synthetic-api-key"
REQUEST = LLMRequest((LLMMessage("user", PROMPT),))
LOCAL_RUNTIME = {"cloud": {"disabled": True, "source": "env"}}
LOCAL_MODEL = {"model_info": {"general.architecture": "qwen2"}}


def provider_for(handler, *, preflight=None, **settings) -> LLMProvider:
    async def dispatch(request):
        if request.url.path == "/api/status":
            assert request.method == "GET"
            assert request.content == b""
        elif request.url.path == "/api/show":
            assert request.method == "POST"
            assert set(json.loads(request.content)) == {"model"}
        else:
            assert request.url.path == "/api/chat"
            result = handler(request)
            return await result if inspect.isawaitable(result) else result
        assert PROMPT.encode() not in request.content
        assert "authorization" not in request.headers
        assert "x-goog-api-key" not in request.headers
        assert not request.url.query
        if preflight is not None:
            result = preflight(request)
            return await result if inspect.isawaitable(result) else result
        payload = LOCAL_RUNTIME if request.url.path == "/api/status" else LOCAL_MODEL
        return httpx.Response(200, json=payload)

    return OllamaProvider(
        Settings(_env_file=None, GEMINI_API_KEY=KEY, **settings),
        transport=httpx.MockTransport(dispatch),
    )


def test_chat_formats_roles_and_sets_resource_limits(monkeypatch, caplog):
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    caplog.set_level(logging.DEBUG)

    def respond(request):
        assert request.method == "POST"
        assert str(request.url) == "http://[::1]:11435/api/chat"
        assert request.extensions["timeout"]["read"] == 3
        assert json.loads(request.content) == {
            "model": "qwen2.5:1.5b",
            "messages": [
                {"role": "system", "content": "Use plain language."},
                {"role": "user", "content": "Hello"},
                {"role": "assistant", "content": "Hi"},
                {"role": "user", "content": PROMPT},
            ],
            "stream": False,
            "keep_alive": 0,
            "options": {"num_ctx": 2048, "num_predict": 128},
        }
        logging.getLogger("httpcore.http11").debug("%s %s", PROMPT, REPLY)
        return httpx.Response(
            200,
            extensions={"reason_phrase": REPLY.encode()},
            json={
                "message": {"role": "assistant", "content": REPLY},
                "done": True,
                "done_reason": "stop",
            },
        )

    provider = provider_for(
        respond,
        AI_CLOUD_ENABLED=False,
        OLLAMA_BASE_URL="http://[::1]:11435",
        AI_MAX_CONTEXT_TOKENS=2048,
        OLLAMA_MAX_OUTPUT_TOKENS=128,
        OLLAMA_TIMEOUT_SECONDS=3,
    )
    request = LLMRequest((
        LLMMessage("system", "Use plain language."),
        LLMMessage("user", "Hello"),
        LLMMessage("assistant", "Hi"),
        *REQUEST.messages,
    ))
    assert asyncio.run(provider.generate(request)) == LLMResponse(REPLY)
    assert PROMPT not in caplog.text
    assert REPLY not in caplog.text


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (404, LLMUnavailableError),
        (503, LLMUnavailableError),
        (401, LLMAuthenticationError),
        (429, LLMRateLimitError),
        (504, LLMTimeoutError),
        (307, LLMInvalidResponseError),
        (400, LLMInvalidResponseError),
    ],
)
def test_http_failures_are_redacted_and_send_only_one_request(status, error):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            status,
            json={"error": REPLY},
            headers={"location": "https://example.invalid/chat"},
        )

    with pytest.raises(error) as caught:
        asyncio.run(provider_for(respond).generate(REQUEST))
    assert len(requests) == 1
    assert REPLY not in str(caught.value)


@pytest.mark.parametrize(
    ("transport_error", "error"),
    [(httpx.ConnectError, LLMUnavailableError), (httpx.ReadTimeout, LLMTimeoutError)],
)
def test_transport_failures_are_redacted(transport_error, error):
    def respond(request):
        raise transport_error(PROMPT, request=request)

    with pytest.raises(error) as caught:
        asyncio.run(provider_for(respond).generate(REQUEST))
    assert PROMPT not in str(caught.value)
    assert caught.value.__context__ is None


def test_deadline_cancels_a_slow_request():
    async def respond(request):
        await asyncio.sleep(10)

    with pytest.raises(LLMTimeoutError):
        asyncio.run(provider_for(respond, OLLAMA_TIMEOUT_SECONDS=0.2).generate(REQUEST))


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not JSON",
        b"[]",
        b'{"error":"synthetic-private-response"}',
        b'{"done":false,"message":{"role":"assistant","content":"partial"}}',
        b'{"done":true,"done_reason":"length","message":{"role":"assistant","content":"partial"}}',
        b'{"done":true,"message":{"role":"assistant","content":"partial"}}',
        b'{"done":true,"done_reason":"stop","message":{"role":"user","content":"wrong role"}}',
        b'{"done":true,"done_reason":"stop","message":{"role":"assistant","content":""}}',
        b'{"done":true,"done_reason":"stop","message":{"role":"assistant","content":123}}',
    ],
)
def test_invalid_chat_responses(body):
    def respond(request):
        return httpx.Response(200, content=body)

    with pytest.raises(LLMInvalidResponseError) as caught:
        asyncio.run(provider_for(respond).generate(REQUEST))
    assert REPLY not in str(caught.value)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("OLLAMA_MODEL", "some-model:cloud"),
        ("OLLAMA_MODEL", "some-model:20b-cloud"),
        ("OLLAMA_MAX_OUTPUT_TOKENS", 0),
        ("OLLAMA_MAX_OUTPUT_TOKENS", 32769),
    ],
)
def test_invalid_local_settings(field, value):
    with pytest.raises(ValidationError, match=field):
        Settings(_env_file=None, **{field: value})


@pytest.mark.parametrize("source", ["env", "both"])
def test_verified_runtime_checks_status_and_model_before_prompt(source):
    requests = []

    def preflight(request):
        requests.append(request.url.path)
        if request.url.path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": True, "source": source}})
        assert json.loads(request.content) == {"model": "test-model:1b"}
        return httpx.Response(200, json=LOCAL_MODEL)

    def respond(request):
        requests.append(request.url.path)
        assert "x-goog-api-key" not in request.headers
        assert KEY.encode() not in request.content
        assert json.loads(request.content)["messages"] == [{"role": "user", "content": PROMPT}]
        return httpx.Response(200, json={
            "message": {"role": "assistant", "content": REPLY},
            "done": True,
            "done_reason": "stop",
        })

    provider = provider_for(respond, preflight=preflight, OLLAMA_MODEL="test-model:1b")
    assert asyncio.run(provider.generate(REQUEST)) == LLMResponse(REPLY)
    assert requests == ["/api/status", "/api/show", "/api/chat"]


def unexpected_chat(request):
    pytest.fail("Unverified runtime or model received a prompt")


@pytest.mark.parametrize(
    ("status", "payload", "error"),
    [
        (200, {"cloud": {"disabled": False, "source": "none"}}, LLMConfigurationError),
        (200, {"cloud": {"disabled": True, "source": "config"}}, LLMConfigurationError),
        (200, {"cloud": {"disabled": "true", "source": "env"}}, LLMConfigurationError),
        (200, {"cloud": {"disabled": True, "source": "unknown"}}, LLMConfigurationError),
        (200, {"cloud": {"disabled": True}}, LLMConfigurationError),
        (200, {"disabled": True, "source": "env"}, LLMConfigurationError),
        (200, [], LLMInvalidResponseError),
        (307, LOCAL_RUNTIME, LLMConfigurationError),
        (404, LOCAL_RUNTIME, LLMConfigurationError),
        (503, LOCAL_RUNTIME, LLMUnavailableError),
        (504, LOCAL_RUNTIME, LLMTimeoutError),
    ],
)
def test_unverified_cloud_status_never_sends_prompt(status, payload, error, monkeypatch, caplog):
    monkeypatch.setenv("OLLAMA_NO_CLOUD", "1")
    caplog.set_level(logging.DEBUG)
    requests = []

    def preflight(request):
        requests.append(request.url.path)
        logging.getLogger("httpcore.http11").debug("%s %s %s", KEY, PROMPT, REPLY)
        return httpx.Response(
            status, json=payload, headers={"location": "https://example.invalid/api/status"},
            extensions={"reason_phrase": REPLY.encode()},
        )

    with pytest.raises(error) as caught:
        asyncio.run(provider_for(unexpected_chat, preflight=preflight).generate(REQUEST))
    assert requests == ["/api/status"]
    for value in (KEY, PROMPT, REPLY):
        assert value not in str(caught.value)
        assert value not in caplog.text


@pytest.mark.parametrize(
    ("transport_error", "provider_error", "category"),
    [
        (httpx.ConnectError, LLMUnavailableError, "unavailable"),
        (httpx.ReadTimeout, LLMTimeoutError, "timeout"),
    ],
)
def test_unreachable_status_is_terminal_and_sanitized(
    transport_error, provider_error, category, caplog
):
    def preflight(request):
        assert request.url.path == "/api/status"
        raise transport_error(f"{KEY} {PROMPT}", request=request)

    with pytest.raises(provider_error) as caught:
        asyncio.run(provider_for(unexpected_chat, preflight=preflight).generate(REQUEST))
    assert caught.value.__context__ is None
    assert f"stage=security_preflight category={category}" in caplog.text
    for value in (KEY, PROMPT):
        assert value not in str(caught.value)
        assert value not in caplog.text


@pytest.mark.parametrize("content", [
    b'{"cloud":{"disabled":false,"disabled":true,"source":"env"}}',
    b'{"cloud": invalid',
])
def test_malformed_status_never_sends_prompt(content):
    def preflight(request):
        assert request.url.path == "/api/status"
        return httpx.Response(200, content=content)

    with pytest.raises(LLMInvalidResponseError, match="malformed verification metadata") as caught:
        asyncio.run(provider_for(unexpected_chat, preflight=preflight).generate(REQUEST))
    assert caught.value.__context__ is None


def test_verification_deadline_is_terminal():
    async def preflight(request):
        await asyncio.Future()

    provider = provider_for(unexpected_chat, preflight=preflight, OLLAMA_TIMEOUT_SECONDS=0.03)
    with pytest.raises(LLMTimeoutError):
        asyncio.run(provider.generate(REQUEST))


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (200, {
            "model_info": {},
            "remote_host": "https://ollama.com",
            "remote_model": "upstream:cloud",
        }),
        (403, {"error": "cloud inference is disabled"}),
        (404, {"error": "model not found"}),
        (200, {}),
    ],
)
def test_remote_or_unverifiable_model_alias_never_receives_prompt(status, payload):
    requests = []

    def preflight(request):
        requests.append(request.url.path)
        if request.url.path == "/api/status":
            return httpx.Response(200, json=LOCAL_RUNTIME)
        assert json.loads(request.content) == {"model": "customer-assistant:latest"}
        return httpx.Response(status, json=payload)

    provider = provider_for(
        unexpected_chat, preflight=preflight, OLLAMA_MODEL="customer-assistant:latest"
    )
    with pytest.raises(LLMConfigurationError, match="configured model is local"):
        asyncio.run(provider.generate(REQUEST))
    assert requests == ["/api/status", "/api/show"]
