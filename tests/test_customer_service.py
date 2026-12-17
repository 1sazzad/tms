import pytest

from app.services import customer
from app.services.exceptions import (
    NotFoundError,
    ValidationError,
)


def test_create_customer(db_session):
    result = customer.create_customer(
        db_session,
        name="  Test Customer  ",
        phone="   ",
    )

    assert result.id is not None
    assert result.name == "Test Customer"
    assert result.phone is None


def test_get_customer(db_session):
    created = customer.create_customer(
        db_session, name="Test Customer"
    )

    result = customer.get_customer(
        db_session, created.id
    )

    assert result.id == created.id


def test_customer_not_found(db_session):
    with pytest.raises(NotFoundError):
        customer.get_customer(db_session, 999)


@pytest.mark.parametrize(
    "field,length",
    [
        ("name", 151),
        ("phone", 21),
        ("email", 255),
    ],
)
def test_invalid_field_length(
    db_session, field, length
):
    with pytest.raises(ValidationError):
        customer.create_customer(
            db_session,
            **{field: "x" * length},
        )

    assert not db_session.in_transaction()