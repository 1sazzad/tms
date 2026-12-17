from datetime import datetime
from typing import Literal

from app.schemas.base import PositiveID, RequestSchema, ResponseSchema


ConversationChannel = Literal["chat", "voice"]
TerminalConversationStatus = Literal["completed", "failed"]
ConversationStatus = Literal["active", TerminalConversationStatus]


class ConversationCreate(RequestSchema):
    channel: ConversationChannel
    customer_id: PositiveID | None = None


class ConversationFinish(RequestSchema):
    status: TerminalConversationStatus = "completed"


class ConversationResponse(ResponseSchema):
    id: int
    customer_id: int | None
    channel: ConversationChannel
    status: ConversationStatus
    created_at: datetime
    ended_at: datetime | None
