import asyncio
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
from app.ai.providers.gemini import GeminiProvider
from app.ai.types import LLMMessage, LLMRequest, LLMResponse
from app.core.config import Settings

KEY = "synthetic-api-credential"
PROMPT = "synthetic-private-prompt"
RESPONSE = "synthetic-private-response"
REQUEST = LLMRequest((LLMMessage("user", PROMPT),))


def provider_for(handler, **overrides) -> LLMProvider:
    settings = Settings(
        _env_file=None, AI_CLOUD_ENABLED=True, GEMINI_API_KEY=KEY, **overrides
    )
    return GeminiProvider(settings, transport=httpx.MockTransport(handler))


def test_generate_content_request_and_response(monkeypatch, caplog):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    caplog.set_level(logging.DEBUG)

    def respond(request):
        assert request.method == "POST"
        assert str(request.url) == (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.5-flash-lite:generateContent"
        )
        assert request.headers["x-goog-api-key"] == KEY
        assert KEY.encode() not in request.content
        assert request.extensions["timeout"]["read"] == 2
        assert json.loads(request.content) == {
            "systemInstruction": {"parts": [{"text": "First"}, {"text": "Second"}]},
            "contents": [
                {"role": "user", "parts": [{"text": "Hello"}]},
                {"role": "model", "parts": [{"text": "Hi"}]},
                {"role": "user", "parts": [{"text": PROMPT}]},
            ],
            "generationConfig": {"maxOutputTokens": 128},
        }
        logging.getLogger("httpcore.http11").debug("%s %s %s", KEY, PROMPT, RESPONSE)
        return httpx.Response(
            200,
            extensions={"reason_phrase": RESPONSE.encode()},
            json={"candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [
                    {"text": "Hidden thought", "thought": True},
                    {"text": "Hello"},
                    {"text": " there"},
                ]},
            }]},
        )

    request = LLMRequest((
        LLMMessage("system", "First"),
        LLMMessage("user", "Hello"),
        LLMMessage("assistant", "Hi"),
        LLMMessage("system", "Second"),
        *REQUEST.messages,
    ))
    provider = provider_for(respond, GEMINI_TIMEOUT_SECONDS=2, GEMINI_MAX_OUTPUT_TOKENS=128)
    assert asyncio.run(provider.generate(request)) == LLMResponse("Hello there")
    for value in (KEY, PROMPT, RESPONSE):
        assert value not in caplog.text


@pytest.mark.parametrize(
    ("status", "reason", "error"),
    [
        (400, "API_KEY_INVALID", LLMAuthenticationError),
        (401, None, LLMAuthenticationError),
        (403, None, LLMAuthenticationError),
        (404, None, LLMConfigurationError),
        (429, None, LLMRateLimitError),
        (408, None, LLMTimeoutError),
        (504, None, LLMTimeoutError),
        (503, None, LLMUnavailableError),
        (400, None, LLMInvalidResponseError),
        (307, None, LLMInvalidResponseError),
    ],
)
def test_http_errors_are_redacted_and_never_retried(status, reason, error):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            status,
            headers={"location": "https://example.invalid/"},
            json={"error": {"message": RESPONSE, "details": [{"reason": reason}]}},
        )

    with pytest.raises(error) as caught:
        asyncio.run(provider_for(respond).generate(REQUEST))
    assert len(requests) == 1
    assert RESPONSE not in str(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.parametrize(
    ("transport_error", "error"),
    [(httpx.ReadTimeout, LLMTimeoutError), (httpx.ConnectError, LLMUnavailableError)],
)
def test_transport_errors_are_redacted(transport_error, error):
    def respond(request):
        raise transport_error(f"{KEY} {PROMPT}", request=request)

    with pytest.raises(error) as caught:
        asyncio.run(provider_for(respond).generate(REQUEST))
    assert KEY not in str(caught.value)
    assert PROMPT not in str(caught.value)
    assert caught.value.__context__ is None


def test_total_deadline_applies_to_mock_transport():
    async def respond(request):
        await asyncio.sleep(10)

    with pytest.raises(LLMTimeoutError):
        asyncio.run(provider_for(respond, GEMINI_TIMEOUT_SECONDS=0.01).generate(REQUEST))


@pytest.mark.parametrize(
    "body",
    [
        b"not-json",
        b"[]",
        b'{"promptFeedback":{"blockReason":"SAFETY"}}',
        b'{"candidates":[]}',
        b'{"candidates":[null]}',
        b'{"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}',
        b'{"candidates":[{"finishReason":"MAX_TOKENS","content":{"parts":[{"text":"partial"}]}}]}',
        b'{"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":" "}]}}]}',
        b'{"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":7}]}}]}',
    ],
)
def test_invalid_responses(body):
    def respond(request):
        return httpx.Response(200, content=body)

    with pytest.raises(LLMInvalidResponseError):
        asyncio.run(provider_for(respond).generate(REQUEST))


def test_disabled_cloud_access_sends_no_request():
    def respond(request):
        pytest.fail("Cloud inference must not send a request when disabled")

    settings = Settings(_env_file=None, AI_CLOUD_ENABLED=False, GEMINI_API_KEY=KEY)
    provider = GeminiProvider(settings, transport=httpx.MockTransport(respond))
    with pytest.raises(LLMConfigurationError, match="Cloud inference is disabled"):
        asyncio.run(provider.generate(REQUEST))


@pytest.mark.parametrize("limit", [0, 65537])
def test_output_limit_validation(limit):
    with pytest.raises(ValidationError, match="GEMINI_MAX_OUTPUT_TOKENS"):
        Settings(_env_file=None, GEMINI_MAX_OUTPUT_TOKENS=limit)
