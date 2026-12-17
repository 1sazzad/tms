import logging
import traceback

from fastapi import Request, status
from fastapi.responses import JSONResponse

from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceError,
    ValidationError,
)


logger = logging.getLogger(__name__)


async def handle_service_error(request: Request, exc: ServiceError) -> JSONResponse:
    match exc:
        case NotFoundError():
            status_code = status.HTTP_404_NOT_FOUND
        case ValidationError():
            status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
        case ConflictError():
            status_code = status.HTTP_409_CONFLICT
        case _:
            return await handle_unexpected_error(request, exc)

    return JSONResponse(status_code=status_code, content={"detail": str(exc)})


async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
    # Frame names and line numbers give context without logging exception text.
    frames = traceback.extract_tb(exc.__traceback__)
    location = " -> ".join(f"{frame.name}:{frame.lineno}" for frame in frames)
    logger.error("Unhandled %s at %s", type(exc).__name__, location)

    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error"},
    )
