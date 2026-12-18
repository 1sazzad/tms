from fastapi import APIRouter, Depends, HTTPException, status

from app.api.dependencies import (
    CurrentAccount,
    DatabaseSession,
    PositivePathID,
    require_customer_access,
    require_operator,
)
from app.schemas.customer import (
    CustomerCreate,
    CustomerResponse,
    VoicePreferencesResponse,
    VoicePreferencesUpdate,
)
from app.services import customer


router = APIRouter(prefix="/customers", tags=["Customers"])


@router.post(
    "",
    response_model=CustomerResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_operator)],
)
def create_customer(payload: CustomerCreate, db: DatabaseSession):
    return customer.create_customer(db, **payload.model_dump())


@router.get("/{customer_id}", response_model=CustomerResponse)
def get_customer(customer_id: PositivePathID, account: CurrentAccount, db: DatabaseSession):
    require_customer_access(account, customer_id)
    return customer.get_customer(db, customer_id)


@router.get("/{customer_id}/voice-preferences", response_model=VoicePreferencesResponse)
def get_voice_preferences(customer_id: PositivePathID, account: CurrentAccount, db: DatabaseSession):
    require_customer_access(account, customer_id)
    return customer.get_customer(db, customer_id)


@router.put("/{customer_id}/voice-preferences", response_model=VoicePreferencesResponse)
def set_voice_preferences(
    customer_id: PositivePathID,
    payload: VoicePreferencesUpdate,
    account: CurrentAccount,
    db: DatabaseSession,
):
    require_customer_access(account, customer_id)
    if account == "operator":
        raise HTTPException(403, "Only the customer may set voice preferences")
    return customer.set_voice_preferences(db, customer_id, **payload.model_dump())
