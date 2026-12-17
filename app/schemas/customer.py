from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator

from app.schemas.base import RequestSchema, ResponseSchema


def _trimmed_length_limit(max_length: int) -> AfterValidator:
    def validate(value: str) -> str:
        if len(value.strip()) > max_length:
            raise ValueError(f"Must be at most {max_length} characters after trimming")
        return value

    return AfterValidator(validate)


class CustomerCreate(RequestSchema):
    name: Annotated[str, _trimmed_length_limit(150)] | None = None
    phone: Annotated[str, _trimmed_length_limit(20)] | None = None
    email: Annotated[str, _trimmed_length_limit(254)] | None = None


class CustomerResponse(ResponseSchema):
    id: int
    name: str | None
    phone: str | None
    email: str | None
    created_at: datetime
    updated_at: datetime
