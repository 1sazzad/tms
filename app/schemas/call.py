from datetime import datetime
from typing import Literal

from app.schemas.base import PositiveID, RequestSchema, ResponseSchema


CallDirection = Literal["incoming", "outgoing"]
CallStatus = Literal[
    "pending", "ringing", "connected", "completed", "failed", "cancelled", "missed"
]


class CallCreate(RequestSchema):
    conversation_id: PositiveID
    direction: CallDirection


class CallStatusUpdate(RequestSchema):
    status: CallStatus


class CallResponse(ResponseSchema):
    id: int
    conversation_id: int
    direction: CallDirection
    status: CallStatus
    started_at: datetime | None
    ended_at: datetime | None
    created_at: datetime
