import json

import httpx

from app.ai.exceptions import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from app.ai.providers._http import json_object, post_json, read_response
from app.ai.providers._ollama_transport import OllamaTransport
from app.ai.types import LLMRequest, LLMResponse
from app.core.config import Settings


class OllamaProvider:
    """Text-only adapter for a loopback Ollama server."""

    def __init__(
        self, settings: Settings, *, transport: httpx.MockTransport | None = None
    ) -> None:
        if transport is not None and type(transport) is not httpx.MockTransport:
            raise LLMConfigurationError("Ollama requires its single-connection transport")
        self._settings = settings
        self._transport = transport

    async def generate(self, request: LLMRequest) -> LLMResponse:
        settings = self._settings
        messages = _chat_messages(request)
        base_url = str(settings.OLLAMA_BASE_URL).rstrip("/")
        model = settings.OLLAMA_MODEL

        async def verify(client: httpx.AsyncClient) -> None:
            await _verify_local_runtime(client, base_url, model)

        response = await post_json(
            f"{base_url}/api/chat",
            {
                "model": model,
                "messages": messages,
                "stream": False,
                "keep_alive": 0,
                "options": {
                    "num_ctx": settings.AI_MAX_CONTEXT_TOKENS,
                    "num_predict": settings.OLLAMA_MAX_OUTPUT_TOKENS,
                },
            },
            provider="Ollama",
            timeout=settings.OLLAMA_TIMEOUT_SECONDS,
            transport=self._transport or OllamaTransport(httpx.URL(base_url)),
            preflight=verify,
        )
        _check_status(response)
        return _read_response(response)


async def _verify_local_runtime(client: httpx.AsyncClient, base_url: str, model: str) -> None:
    status = await read_response(client, "GET", f"{base_url}/api/status")
    runtime = _verification_object(status)
    cloud = runtime.get("cloud")
    # An environment-backed disable cannot be turned off through Ollama's UI.
    if (
        status.status_code != 200
        or "error" in runtime
        or not isinstance(cloud, dict)
        or cloud.get("disabled") is not True
        or cloud.get("source") not in ("env", "both")
    ):
        raise LLMConfigurationError("Ollama must verify its server-side cloud disable")

    metadata = await read_response(client, "POST", f"{base_url}/api/show", body={"model": model})
    details = _verification_object(metadata)
    if (
        metadata.status_code != 200
        or "error" in details
        or not isinstance(details.get("model_info"), dict)
        or "remote_host" in details
        or "remote_model" in details
    ):
        raise LLMConfigurationError("Ollama could not verify the configured model is local")


def _verification_object(response: httpx.Response) -> dict:
    _check_status(response, preflight=True)
    if response.status_code != 200:
        return {}

    def unique_fields(pairs: list[tuple[str, object]]) -> dict:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate Ollama verification fields")
        return fields

    try:
        payload = json.loads(response.content, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        pass
    else:
        if isinstance(payload, dict):
            return payload
    raise LLMInvalidResponseError("Ollama returned malformed verification metadata")


def _chat_messages(request: LLMRequest) -> list[dict[str, str]]:
    messages = []
    for message in request.messages:
        if message.role not in ("system", "user", "assistant"):
            raise LLMInvalidResponseError("Ollama received an unsupported message role")
        if not isinstance(message.content, str) or not message.content.strip():
            raise LLMInvalidResponseError("Ollama requires nonblank text messages")
        messages.append({"role": message.role, "content": message.content})
    if not any(message["role"] != "system" for message in messages):
        raise LLMInvalidResponseError("Ollama requires conversation messages")
    return messages


def _check_status(response: httpx.Response, *, preflight: bool = False) -> None:
    status = response.status_code
    if response.is_success:
        return
    if status in (408, 504):
        raise LLMTimeoutError("Ollama inference timed out")
    if status >= 500 or status == 499:
        raise LLMUnavailableError("Ollama is unavailable")
    if preflight:
        # Other statuses cannot establish trust and are rejected by the security checks.
        return
    if status in (401, 403):
        raise LLMAuthenticationError("Ollama access was denied")
    if status == 429:
        raise LLMRateLimitError("Ollama rejected the request due to usage limits")
    if status == 404:
        raise LLMUnavailableError("Ollama model or chat endpoint is unavailable")
    raise LLMInvalidResponseError("Ollama returned an unexpected HTTP status")


def _read_response(response: httpx.Response) -> LLMResponse:
    payload = json_object(response)
    if (
        "error" in payload
        or payload.get("done") is not True
        or payload.get("done_reason") != "stop"
    ):
        raise LLMInvalidResponseError("Ollama did not complete the response")

    message = payload.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise LLMInvalidResponseError("Ollama did not return an assistant message")
    if message.get("tool_calls"):
        raise LLMInvalidResponseError("Ollama returned an unsupported tool call")
    text = message.get("content")
    if not isinstance(text, str) or not text.strip():
        raise LLMInvalidResponseError("Ollama did not return nonblank text")
    return LLMResponse(content=text)
