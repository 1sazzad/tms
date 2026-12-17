from fastapi import APIRouter, status

from app.api.dependencies import DatabaseSession, PositivePathID
from app.schemas.customer import CustomerCreate, CustomerResponse
from app.services import customer


router = APIRouter(prefix="/customers", tags=["Customers"])


@router.post("", response_model=CustomerResponse, status_code=status.HTTP_201_CREATED)
def create_customer(payload: CustomerCreate, db: DatabaseSession):
    return customer.create_customer(db, **payload.model_dump())


@router.get("/{customer_id}", response_model=CustomerResponse)
def get_customer(customer_id: PositivePathID, db: DatabaseSession):
    return customer.get_customer(db, customer_id)
