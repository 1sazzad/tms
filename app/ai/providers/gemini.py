import httpx

from app.ai.exceptions import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from app.ai.providers._http import json_object, post_json
from app.ai.types import LLMRequest, LLMResponse
from app.core.config import Settings

_API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider:
    """Text-only Gemini GenerateContent adapter."""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._transport = transport

    async def generate(self, request: LLMRequest) -> LLMResponse:
        settings = self._settings
        if not settings.AI_CLOUD_ENABLED:
            raise LLMConfigurationError("Cloud inference is disabled")
        credential = settings.GEMINI_API_KEY
        key = credential.get_secret_value() if credential is not None else ""
        if not key or any(not 33 <= ord(character) <= 126 for character in key):
            raise LLMAuthenticationError("Gemini credentials are missing or invalid")

        body = _request_body(request, settings.GEMINI_MAX_OUTPUT_TOKENS)
        response = await post_json(
            f"{_API_ROOT}/{settings.GEMINI_MODEL}:generateContent",
            body,
            provider="Gemini",
            timeout=settings.GEMINI_TIMEOUT_SECONDS,
            transport=self._transport,
            headers={"x-goog-api-key": key},
        )
        _check_status(response)
        return _read_response(response)


def _request_body(request: LLMRequest, output_limit: int) -> dict:
    roles = {"user": "user", "assistant": "model"}
    contents = []
    instructions = []
    for message in request.messages:
        if not isinstance(message.content, str) or not message.content.strip():
            raise LLMInvalidResponseError("Gemini requires nonblank text messages")
        part = {"text": message.content}
        if message.role == "system":
            instructions.append(part)
        elif message.role in roles:
            contents.append({"role": roles[message.role], "parts": [part]})
        else:
            raise LLMInvalidResponseError("Gemini received an unsupported message role")
    if not contents:
        raise LLMInvalidResponseError("Gemini requires conversation messages")
    body = {
        "contents": contents,
        "generationConfig": {"maxOutputTokens": output_limit},
    }
    if instructions:
        body["systemInstruction"] = {"parts": instructions}
    return body


def _has_invalid_key(response: httpx.Response) -> bool:
    error = json_object(response).get("error")
    details = error.get("details") if isinstance(error, dict) else None
    return isinstance(details, list) and any(
        isinstance(detail, dict) and detail.get("reason") == "API_KEY_INVALID"
        for detail in details
    )


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if response.is_success:
        return
    if status in (401, 403) or (status == 400 and _has_invalid_key(response)):
        raise LLMAuthenticationError("Gemini authentication failed")
    if status == 404:
        raise LLMConfigurationError("The configured Gemini model or endpoint was not found")
    if _is_safety_blocked(json_object(response)):
        raise LLMInvalidResponseError("Gemini blocked the response")
    if status == 429:
        raise LLMRateLimitError("Gemini rejected the request due to usage limits")
    if status in (408, 504):
        raise LLMTimeoutError("Gemini inference timed out")
    if status >= 500:
        raise LLMUnavailableError("Gemini is unavailable")
    raise LLMInvalidResponseError("Gemini returned an unexpected HTTP status")


def _is_safety_blocked(payload: dict) -> bool:
    feedback = payload.get("promptFeedback")
    if isinstance(feedback, dict) and feedback.get("blockReason"):
        return True
    candidates = payload.get("candidates")
    if not isinstance(candidates, list):
        return False
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if candidate.get("finishReason") in (
            "SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII",
            "IMAGE_SAFETY", "IMAGE_PROHIBITED_CONTENT", "IMAGE_RECITATION", "MODEL_ARMOR",
        ):
            return True
        ratings = candidate.get("safetyRatings")
        if isinstance(ratings, list) and any(
            isinstance(rating, dict) and rating.get("blocked") is True for rating in ratings
        ):
            return True
    return False


def _read_response(response: httpx.Response) -> LLMResponse:
    payload = json_object(response)
    feedback = payload.get("promptFeedback", {})
    if not isinstance(feedback, dict) or _is_safety_blocked(payload) or "error" in payload:
        raise LLMInvalidResponseError("Gemini returned a blocked or invalid response")
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or len(candidates) != 1:
        raise LLMInvalidResponseError("Gemini did not return one candidate")
    candidate = candidates[0]
    if not isinstance(candidate, dict) or candidate.get("finishReason") != "STOP":
        raise LLMInvalidResponseError("Gemini did not finish generating a response")
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list) or not parts:
        raise LLMInvalidResponseError("Gemini response is missing text parts")

    text_parts = []
    for part in parts:
        if not isinstance(part, dict) or not isinstance(part.get("text"), str):
            raise LLMInvalidResponseError("Gemini returned an invalid text part")
        thought = part.get("thought", False)
        if not isinstance(thought, bool):
            raise LLMInvalidResponseError("Gemini returned an invalid text part")
        if not thought:
            text_parts.append(part["text"])
    text = "".join(text_parts)
    if not text.strip():
        raise LLMInvalidResponseError("Gemini returned empty text")
    return LLMResponse(content=text)
