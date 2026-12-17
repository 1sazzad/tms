from typing import Protocol

from app.ai.types import LLMRequest, LLMResponse


class LLMProvider(Protocol):
    """Asynchronous interface for text generation."""

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Generate a response or raise an error from app.ai.exceptions."""
        ...
