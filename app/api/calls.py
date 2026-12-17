from fastapi import APIRouter, status

from app.api.dependencies import DatabaseSession, PositivePathID
from app.schemas.call import CallCreate, CallResponse, CallStatusUpdate
from app.services import call


router = APIRouter(prefix="/calls", tags=["Calls"])


@router.post("", response_model=CallResponse, status_code=status.HTTP_201_CREATED)
def create_call(payload: CallCreate, db: DatabaseSession):
    return call.create_call(db, **payload.model_dump())


@router.get("/{conversation_id}", response_model=CallResponse)
def get_call(conversation_id: PositivePathID, db: DatabaseSession):
    return call.get_call(db, conversation_id)


@router.patch("/{conversation_id}/status", response_model=CallResponse)
def update_call_status(
    conversation_id: PositivePathID,
    payload: CallStatusUpdate,
    db: DatabaseSession,
):
    return call.update_call_status(db, conversation_id, status=payload.status)
