from typing import Annotated

from fastapi import Depends, Path
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.base import SQLITE_MAX_ID


DatabaseSession = Annotated[Session, Depends(get_db)]
PositivePathID = Annotated[int, Path(gt=0, le=SQLITE_MAX_ID)]
