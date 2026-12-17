import asyncio

import pytest
from pydantic import SecretStr, ValidationError

from app.ai.exceptions import (
    LLMAuthenticationError,
    LLMInvalidResponseError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from app.ai.providers import LLMProvider
from app.ai.types import LLMMessage, LLMRequest, LLMResponse
from app.core.config import Settings


def test_provider_contract_supports_async_structural_implementation():
    class StubProvider:
        async def generate(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(content=request.messages[-1].content)

    provider: LLMProvider = StubProvider()
    request = LLMRequest(messages=(LLMMessage(role="user", content="Hello"),))
    assert asyncio.run(provider.generate(request)) == LLMResponse(content="Hello")


@pytest.mark.parametrize(
    "error",
    [
        LLMTimeoutError,
        LLMUnavailableError,
        LLMRateLimitError,
        LLMAuthenticationError,
        LLMInvalidResponseError,
    ],
)
def test_provider_errors_have_a_common_base(error):
    with pytest.raises(LLMProviderError):
        raise error()


def test_ai_defaults(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)

    assert settings.AI_CLOUD_ENABLED is False
    assert settings.GEMINI_API_KEY is None
    assert settings.OLLAMA_BASE_URL.host == "127.0.0.1"
    assert settings.AI_MAX_CONTEXT_TOKENS == 4096
    assert settings.GEMINI_TIMEOUT_SECONDS == 30
    assert settings.OLLAMA_TIMEOUT_SECONDS == 60


def test_cloud_opt_in_reads_and_redacts_environment_key(monkeypatch):
    key = "synthetic-test-key"
    monkeypatch.setenv("AI_CLOUD_ENABLED", "true")
    monkeypatch.setenv("GEMINI_API_KEY", key)

    settings = Settings(_env_file=None)

    assert settings.AI_CLOUD_ENABLED
    assert isinstance(settings.GEMINI_API_KEY, SecretStr)
    assert settings.GEMINI_API_KEY.get_secret_value() == key
    assert key not in repr(settings)
    assert "GEMINI_API_KEY" not in settings.model_dump()
    assert key not in settings.model_dump_json()


@pytest.mark.parametrize("key", [None, "", "   "])
def test_cloud_opt_in_requires_nonblank_key(key):
    with pytest.raises(ValidationError, match="Gemini API key is required"):
        Settings(_env_file=None, AI_CLOUD_ENABLED=True, GEMINI_API_KEY=key)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("AI_CLOUD_ENABLED", "maybe"),
        ("AI_MAX_CONTEXT_TOKENS", 0),
        ("AI_MAX_CONTEXT_TOKENS", 32769),
        ("GEMINI_MODEL", " "),
        ("OLLAMA_MODEL", ""),
        ("GEMINI_TIMEOUT_SECONDS", 0),
        ("GEMINI_TIMEOUT_SECONDS", float("inf")),
        ("OLLAMA_TIMEOUT_SECONDS", 121),
        ("OLLAMA_TIMEOUT_SECONDS", float("nan")),
        ("OLLAMA_BASE_URL", "http://192.0.2.1:11434"),
        ("OLLAMA_BASE_URL", "ftp://localhost"),
        ("OLLAMA_BASE_URL", "http://user:synthetic-url-secret@localhost"),
        ("OLLAMA_BASE_URL", "http://localhost/?key=synthetic-url-secret"),
        ("OLLAMA_BASE_URL", "http://localhost/#synthetic-url-secret"),
    ],
)
def test_invalid_ai_settings(field, value):
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None, **{field: value})

    assert exc.value.errors(include_input=False)[0]["loc"] == (field,)
    assert "synthetic-url-secret" not in str(exc.value)
