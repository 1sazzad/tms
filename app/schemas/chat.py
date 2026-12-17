from pydantic import Field, field_validator

from app.core.config import settings
from app.schemas.base import RequestSchema, ResponseSchema


class ChatRequest(RequestSchema):
    content: str = Field(
        min_length=1,
        max_length=settings.AI_MAX_CONTEXT_TOKENS,
        description="Nonblank text within the configured UTF-8 byte limit.",
    )

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message content cannot be empty")
        if len(value.encode("utf-8")) > settings.AI_MAX_CONTEXT_TOKENS:
            raise ValueError("Message content exceeds the chat input limit")
        return value


class ChatResponse(ResponseSchema):
    conversation_id: int
    user_message_id: int
    assistant_message_id: int
    content: str


class ChatError(ResponseSchema):
    detail: str
