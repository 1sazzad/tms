import asyncio
import logging

import httpx
import pytest
from pydantic import ValidationError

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
from app.ai.providers.gemini import GeminiProvider
from app.ai.types import LLMMessage, LLMRequest, LLMResponse, LLMResponseMetadata
from app.core.config import Settings

REQUEST = LLMRequest((LLMMessage("user", "synthetic private prompt"),))
REPLY = "synthetic private reply"


class StubProvider:
    def __init__(self, action=None):
        self.action = action
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        if isinstance(self.action, BaseException):
            raise self.action
        if self.action is not None:
            return await self.action(request)
        return LLMResponse(REPLY)


def settings_for(*, cloud_enabled=True, **overrides):
    return Settings(
        _env_file=None,
        AI_CLOUD_ENABLED=cloud_enabled,
        GEMINI_API_KEY="synthetic-private-key",
        **overrides,
    )


@pytest.mark.parametrize(("cloud_enabled", "selected"), [(True, "gemini"), (False, "ollama")])
def test_routes_and_reports_provider(cloud_enabled, selected):
    gemini, ollama = StubProvider(), StubProvider()
    orchestrator = AIOrchestrator(settings_for(cloud_enabled=cloud_enabled), gemini=gemini, ollama=ollama)

    assert asyncio.run(orchestrator.generate(REQUEST)) == LLMResponse(
        REPLY, LLMResponseMetadata(selected)
    )
    assert gemini.requests == ([REQUEST] if cloud_enabled else [])
    assert ollama.requests == ([] if cloud_enabled else [REQUEST])


@pytest.mark.parametrize("error", [LLMTimeoutError, LLMUnavailableError, LLMRateLimitError])
def test_transient_gemini_failure_falls_back_once(error, caplog):
    caplog.set_level(logging.INFO, logger="app.ai.orchestrator")
    gemini, ollama = StubProvider(error("synthetic private error")), StubProvider()
    orchestrator = AIOrchestrator(settings_for(), gemini=gemini, ollama=ollama)

    response = asyncio.run(orchestrator.generate(REQUEST))
    assert response.metadata == LLMResponseMetadata("ollama")
    assert gemini.requests == ollama.requests == [REQUEST]
    assert "fallback primary=gemini provider=ollama" in caplog.text
    assert "latency_ms=" in caplog.text
    assert "synthetic private" not in caplog.text
    assert "synthetic-private-key" not in caplog.text


@pytest.mark.parametrize(
    "error",
    [LLMAuthenticationError, LLMConfigurationError, LLMInvalidResponseError, asyncio.CancelledError],
)
def test_terminal_gemini_failures_do_not_fall_back(error):
    gemini, ollama = StubProvider(error()), StubProvider()
    orchestrator = AIOrchestrator(settings_for(), gemini=gemini, ollama=ollama)

    with pytest.raises(error):
        asyncio.run(orchestrator.generate(REQUEST))
    assert gemini.requests == [REQUEST]
    assert ollama.requests == []


@pytest.mark.parametrize("status", [200, 429, 503])
def test_gemini_safety_block_cannot_trigger_fallback(status):
    def respond(request):
        return httpx.Response(status, json={"promptFeedback": {"blockReason": "SAFETY"}})

    settings = settings_for()
    ollama = StubProvider()
    gemini = GeminiProvider(settings, transport=httpx.MockTransport(respond))
    with pytest.raises(LLMInvalidResponseError):
        asyncio.run(AIOrchestrator(settings, gemini=gemini, ollama=ollama).generate(REQUEST))
    assert ollama.requests == []


@pytest.mark.parametrize("cloud_enabled", [True, False])
def test_ollama_failure_is_terminal(cloud_enabled):
    gemini = StubProvider(LLMUnavailableError())
    ollama = StubProvider(LLMRateLimitError())
    orchestrator = AIOrchestrator(settings_for(cloud_enabled=cloud_enabled), gemini=gemini, ollama=ollama)

    with pytest.raises(LLMRateLimitError):
        asyncio.run(orchestrator.generate(REQUEST))
    assert gemini.requests == ([REQUEST] if cloud_enabled else [])
    assert ollama.requests == [REQUEST]


@pytest.mark.parametrize("expires_in_fallback", [False, True])
def test_total_deadline_covers_both_attempts(expires_in_fallback):
    async def wait_for_deadline(request):
        await asyncio.Future()

    gemini = StubProvider(LLMTimeoutError() if expires_in_fallback else wait_for_deadline)
    ollama = StubProvider(wait_for_deadline)
    orchestrator = AIOrchestrator(
        settings_for(AI_TOTAL_TIMEOUT_SECONDS=0.03), gemini=gemini, ollama=ollama
    )

    with pytest.raises(LLMTimeoutError, match="Total inference deadline"):
        asyncio.run(orchestrator.generate(REQUEST))
    assert gemini.requests == [REQUEST]
    assert ollama.requests == ([REQUEST] if expires_in_fallback else [])


def test_context_includes_system_utf8_bytes_and_largest_output_reserve():
    request = LLMRequest((LLMMessage("system", "界"), LLMMessage("user", "A")))
    gemini, ollama = StubProvider(), StubProvider()
    options = {"GEMINI_MAX_OUTPUT_TOKENS": 5, "OLLAMA_MAX_OUTPUT_TOKENS": 10}

    # 32 request + 32 message overhead + 10 role bytes + 4 text bytes + 10 output.
    settings = settings_for(AI_MAX_CONTEXT_TOKENS=87, **options)
    with pytest.raises(LLMContextLimitError):
        asyncio.run(AIOrchestrator(settings, gemini=gemini, ollama=ollama).generate(request))
    assert gemini.requests == ollama.requests == []

    settings = settings_for(AI_MAX_CONTEXT_TOKENS=88, **options)
    asyncio.run(AIOrchestrator(settings, gemini=gemini, ollama=ollama).generate(request))
    assert gemini.requests == [request]


def test_local_context_does_not_reserve_cloud_output():
    gemini, ollama = StubProvider(), StubProvider()
    settings = settings_for(
        cloud_enabled=False, AI_MAX_CONTEXT_TOKENS=128,
        GEMINI_MAX_OUTPUT_TOKENS=1024, OLLAMA_MAX_OUTPUT_TOKENS=8,
    )

    asyncio.run(AIOrchestrator(settings, gemini=gemini, ollama=ollama).generate(REQUEST))
    assert ollama.requests == [REQUEST]


def test_process_slot_rejects_concurrency_and_is_released_on_cancellation():
    async def check():
        entered = asyncio.Event()

        async def block(request):
            entered.set()
            await asyncio.Future()

        gemini, ollama = StubProvider(block), StubProvider()
        first = AIOrchestrator(settings_for(), gemini=gemini, ollama=ollama)
        second = AIOrchestrator(settings_for(cloud_enabled=False), gemini=gemini, ollama=ollama)
        active = asyncio.create_task(first.generate(REQUEST))
        await entered.wait()
        try:
            with pytest.raises(LLMBusyError):
                await second.generate(REQUEST)
            assert ollama.requests == []
        finally:
            active.cancel()
            with pytest.raises(asyncio.CancelledError):
                await active
        assert ollama.requests == []
        await second.generate(REQUEST)
        assert ollama.requests == [REQUEST]

    asyncio.run(check())


def test_deadline_default_and_setting_validation(monkeypatch):
    monkeypatch.delenv("AI_TOTAL_TIMEOUT_SECONDS", raising=False)
    assert settings_for().AI_TOTAL_TIMEOUT_SECONDS == 90
    with pytest.raises(ValidationError, match="AI_TOTAL_TIMEOUT_SECONDS"):
        settings_for(AI_TOTAL_TIMEOUT_SECONDS=0)
