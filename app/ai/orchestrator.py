import asyncio
import logging
from dataclasses import replace
from threading import Lock
from time import perf_counter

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
from app.ai.providers import LLMProvider
from app.ai.types import LLMRequest, LLMResponse, LLMResponseMetadata, ProviderName
from app.core.config import Settings

logger = logging.getLogger(__name__)

# Nonblocking admission works across event loops and threads in this process.
_inference_slot = Lock()
_fallback_errors = (LLMTimeoutError, LLMUnavailableError, LLMRateLimitError)
_failure_categories = {
    LLMTimeoutError: "timeout",
    LLMUnavailableError: "unavailable",
    LLMRateLimitError: "rate_limit",
    LLMAuthenticationError: "authentication",
    LLMConfigurationError: "configuration",
    LLMInvalidResponseError: "invalid_response",
}


def _failure_category(error: Exception) -> str:
    for error_type, category in _failure_categories.items():
        if isinstance(error, error_type):
            return category
    return "unexpected"


class AIOrchestrator:
    def __init__(
        self,
        settings: Settings,
        *,
        gemini: LLMProvider,
        ollama: LLMProvider,
        allow_fallback: bool = True,
    ) -> None:
        self._settings = settings
        self._gemini = gemini
        self._ollama = ollama
        self._allow_fallback = allow_fallback

    def fits_context(self, request: LLMRequest) -> bool:
        settings = self._settings
        reserved_output = settings.OLLAMA_MAX_OUTPUT_TOKENS
        if settings.AI_CLOUD_ENABLED:
            reserved_output = max(reserved_output, settings.GEMINI_MAX_OUTPUT_TOKENS)
        return _estimate_context_tokens(request) + reserved_output <= settings.AI_MAX_CONTEXT_TOKENS

    async def generate(self, request: LLMRequest) -> LLMResponse:
        if not _inference_slot.acquire(blocking=False):
            logger.info("Inference rejected category=busy")
            raise LLMBusyError("An inference is already active")

        try:
            return await self._generate(request)
        finally:
            _inference_slot.release()

    async def _generate(self, request: LLMRequest) -> LLMResponse:
        settings = self._settings
        cloud_enabled = settings.AI_CLOUD_ENABLED
        if not self.fits_context(request):
            logger.info("Inference rejected category=context_limit")
            raise LLMContextLimitError("Request exceeds the estimated inference context budget")

        loop = asyncio.get_running_loop()
        deadline_at = loop.time() + settings.AI_TOTAL_TIMEOUT_SECONDS
        deadline = asyncio.timeout_at(deadline_at)
        try:
            async with deadline:
                if cloud_enabled:
                    try:
                        response = await self._attempt("gemini", self._gemini, request)
                    except _fallback_errors as error:
                        if not self._allow_fallback:
                            raise
                        if loop.time() >= deadline_at:
                            raise TimeoutError from None
                        logger.info(
                            "Inference fallback primary=gemini provider=ollama category=%s",
                            _failure_category(error),
                        )
                    else:
                        if loop.time() >= deadline_at:
                            raise TimeoutError
                        return response
                response = await self._attempt("ollama", self._ollama, request)
                if loop.time() >= deadline_at:
                    raise TimeoutError
                return response
        except TimeoutError:
            if not deadline.expired() and loop.time() < deadline_at:
                raise
        logger.info("Inference failed category=total_deadline")
        raise LLMTimeoutError("Total inference deadline exceeded")

    @staticmethod
    async def _attempt(
        name: ProviderName, provider: LLMProvider, request: LLMRequest
    ) -> LLMResponse:
        logger.info("Inference provider selected provider=%s", name)
        started = perf_counter()
        category = "success"
        try:
            response = await provider.generate(request)
            return replace(response, metadata=LLMResponseMetadata(provider=name))
        except asyncio.CancelledError:
            category = "cancelled"
            raise
        except Exception as error:
            category = _failure_category(error)
            raise
        finally:
            logger.info(
                "Inference attempt finished provider=%s category=%s latency_ms=%.1f",
                name,
                category,
                (perf_counter() - started) * 1000,
            )


def _estimate_context_tokens(request: LLMRequest) -> int:
    """Budget one token per UTF-8 byte plus 32 request and 16 per-message tokens.

    This usually overestimates text tokens. Provider tokenizers, hidden system
    text, and chat templates may differ, so this is an admission estimate.
    """
    return 32 + sum(
        16 + len(message.role) + len(message.content.encode("utf-8", errors="surrogatepass"))
        for message in request.messages
    )
