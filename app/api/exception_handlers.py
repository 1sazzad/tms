import logging
import traceback

from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.ai.exceptions import (
    LLMBusyError,
    LLMConfigurationError,
    LLMContextLimitError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from app.services.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceError,
    ValidationError,
)


logger = logging.getLogger(__name__)


async def handle_chat_error(request: Request, exc: Exception) -> JSONResponse:
    match exc:
        case NotFoundError():
            code, detail = 404, "Conversation not found"
        case ConflictError() | LLMBusyError():
            code, detail = 409, "Conversation conflict or AI busy"
        case LLMContextLimitError():
            code, detail = 422, "Inference context limit exceeded"
        case RequestValidationError() | ValidationError() | HTTPException(status_code=400):
            code, detail = 422, "Invalid chat request"
        case HTTPException(status_code=401 | 403 | 404):
            return JSONResponse(
                status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers
            )
        case LLMInvalidResponseError():
            code, detail = 502, "Invalid inference response"
        case LLMUnavailableError() | LLMRateLimitError():
            code, detail = 503, "Inference temporarily unavailable"
        case LLMTimeoutError():
            code, detail = 504, "Inference timed out"
        case LLMConfigurationError():
            code, detail = 500, "Internal server error"
        case _:
            return await handle_unexpected_error(request, exc)

    return JSONResponse(status_code=code, content={"detail": detail})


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
