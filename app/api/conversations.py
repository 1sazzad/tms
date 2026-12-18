from fastapi import APIRouter, Depends, status

from app.api.dependencies import (
    CurrentAccount,
    DatabaseSession,
    OwnedConversationID,
    PositivePathID,
    require_customer_access,
    require_operator,
)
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
def create_conversation(payload: ConversationCreate, account: CurrentAccount, db: DatabaseSession):
    require_customer_access(account, payload.customer_id)
    return conversation.create_conversation(db, **payload.model_dump())


@router.get("/{conversation_id}", response_model=ConversationResponse)
def get_conversation(conversation_id: OwnedConversationID, db: DatabaseSession):
    return conversation.get_conversation(db, conversation_id)


@router.patch(
    "/{conversation_id}/finish",
    response_model=ConversationResponse,
    dependencies=[Depends(require_operator)],
)
def finish_conversation(
    conversation_id: PositivePathID,
    payload: ConversationFinish,
    db: DatabaseSession,
):
    return conversation.finish_conversation(db, conversation_id, status=payload.status)
