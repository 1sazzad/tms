from sqlalchemy.orm import Session

from app.models.customer import Customer


def create_customer(
    db: Session,
    *,
    name: str | None = None,
    phone: str | None = None,
    email: str | None = None,
) -> Customer:
    customer = Customer(
        name=name,
        phone=phone,
        email=email,
    )

    db.add(customer)
    db.flush()

    return customer


def get_customer(
    db: Session,
    customer_id: int,
) -> Customer | None:
    return db.get(Customer, customer_id)