from fastapi import APIRouter, status

from app.api.dependencies import DatabaseSession, PositivePathID
from app.schemas.conversation import (
    ConversationCreate,
    ConversationFinish,
    ConversationResponse,
)
from app.services import conversation


router = APIRouter(prefix="/conversations", tags=["Conversations"])


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_conversation(payload: ConversationCreate, db: DatabaseSession):
    return conversation.create_conversation(db, **payload.model_dump())


@router.get("/{conversation_id}", response_model=ConversationResponse)
def get_conversation(conversation_id: PositivePathID, db: DatabaseSession):
    return conversation.get_conversation(db, conversation_id)


@router.patch("/{conversation_id}/finish", response_model=ConversationResponse)
def finish_conversation(
    conversation_id: PositivePathID,
    payload: ConversationFinish,
    db: DatabaseSession,
):
    return conversation.finish_conversation(db, conversation_id, status=payload.status)
