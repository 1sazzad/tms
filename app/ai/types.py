from dataclasses import dataclass
from typing import Literal

ProviderName = Literal["gemini", "ollama"]


@dataclass(frozen=True, slots=True)
class LLMMessage:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class LLMRequest:
    messages: tuple[LLMMessage, ...]


@dataclass(frozen=True, slots=True)
class LLMResponseMetadata:
    provider: ProviderName


@dataclass(frozen=True, slots=True)
class LLMResponse:
    content: str
    metadata: LLMResponseMetadata | None = None
