from fastapi import APIRouter, status

from app.api.dependencies import DatabaseSession, PositivePathID
from app.schemas.message import MessageCreateBody, MessageResponse
from app.services import message


router = APIRouter(prefix="/conversations/{conversation_id}/messages", tags=["Messages"])


@router.post("", response_model=MessageResponse, status_code=status.HTTP_201_CREATED)
def create_message(
    conversation_id: PositivePathID,
    payload: MessageCreateBody,
    db: DatabaseSession,
):
    return message.create_message(
        db, conversation_id=conversation_id, **payload.model_dump()
    )


@router.get("", response_model=list[MessageResponse])
def get_messages(conversation_id: PositivePathID, db: DatabaseSession):
    return message.get_messages(db, conversation_id)
