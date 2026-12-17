from datetime import datetime
from typing import Literal

from pydantic import field_validator

from app.schemas.base import PositiveID, RequestSchema, ResponseSchema


MessageRole = Literal["user", "assistant", "system"]


class MessageCreateBody(RequestSchema):
    role: MessageRole
    content: str

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message content cannot be empty")
        return value


class MessageCreate(MessageCreateBody):
    conversation_id: PositiveID


class MessageResponse(ResponseSchema):
    id: int
    conversation_id: int
    role: MessageRole
    content: str
    created_at: datetime
