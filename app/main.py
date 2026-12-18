from contextlib import asynccontextmanager

from anyio import create_task_group
from fastapi import FastAPI, Request, status
from fastapi.exceptions import WebSocketRequestValidationError
from fastapi.responses import JSONResponse
from starlette.websockets import WebSocket
from app.api.browser import BrowserTickets, router as browser_router

from app.api.calls import router as calls_router
from app.api.calls import ws_router
from app.api.chat import router as chat_router
from app.api.conversations import router as conversations_router
from app.api.customers import router as customers_router
from app.api.dependencies import is_loopback
from app.api.exception_handlers import handle_service_error, handle_unexpected_error
from app.api.health import router as health_router
from app.api.messages import router as messages_router
from app.api.signaling import SignalingHub
from app.core.config import settings
from app.core.logging import install_uvicorn_log_filters
from app.services.exceptions import ServiceError
from app.services.transcript_retention import sweep_transcripts

install_uvicorn_log_filters()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.signaling = SignalingHub()
    app.state.browser_tickets = BrowserTickets()
    async with create_task_group() as tasks:
        tasks.start_soon(sweep_transcripts)
        try:
            yield
        finally:
            tasks.cancel_scope.cancel()


app = FastAPI(
    title=settings.APP_NAME,
    lifespan=lifespan,
    # Starlette's debug responses bypass the generic 500 handler.
    debug=False,
)


@app.middleware("http")
async def require_loopback_peer(request: Request, call_next):
    if is_loopback(request):
        response = await call_next(request)
        if request.url.path.startswith("/api/v1/"):
            response.headers["Cache-Control"] = "no-store"
        return response
    return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": "Forbidden"})


@app.exception_handler(WebSocketRequestValidationError)
async def reject_invalid_socket(websocket: WebSocket, _exc: WebSocketRequestValidationError):
    await websocket.close(code=1008)


app.add_exception_handler(ServiceError, handle_service_error)
app.add_exception_handler(Exception, handle_unexpected_error)

app.include_router(health_router)
app.include_router(customers_router, prefix="/api/v1")
app.include_router(conversations_router, prefix="/api/v1")
app.include_router(chat_router, prefix="/api/v1")
app.include_router(messages_router, prefix="/api/v1")
app.include_router(calls_router, prefix="/api/v1")
app.include_router(ws_router)
app.include_router(browser_router)
