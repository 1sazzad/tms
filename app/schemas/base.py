from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


SQLITE_MAX_ID = 2**63 - 1
PositiveID = Annotated[int, Field(gt=0, le=SQLITE_MAX_ID, strict=True)]


class RequestSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResponseSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)
