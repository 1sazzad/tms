from sqlalchemy.orm import Session

from app.models.customer import Customer
from app.repositories import customer as repository
from app.services.exceptions import (
    NotFoundError,
    ValidationError,
)


def _normalize(
    value: str | None,
    field: str,
    max_length: int,
) -> str | None:
    if value is None:
        return None

    value = value.strip()

    if len(value) > max_length:
        raise ValidationError(
            f"{field} exceeds {max_length} characters"
        )

    return value or None


def create_customer(
    db: Session,
    *,
    name: str | None = None,
    phone: str | None = None,
    email: str | None = None,
) -> Customer:
    with db.begin():
        return repository.create_customer(
            db,
            name=_normalize(name, "name", 150),
            phone=_normalize(phone, "phone", 20),
            email=_normalize(email, "email", 254),
        )


def get_customer(
    db: Session,
    customer_id: int,
) -> Customer:
    with db.begin():
        customer = repository.get_customer(
            db, customer_id
        )

        if customer is None:
            raise NotFoundError("Customer not found")

        return customer