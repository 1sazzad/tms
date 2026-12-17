from ipaddress import IPv6Address, ip_address

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app.api.calls import router as calls_router
from app.api.chat import router as chat_router
from app.api.conversations import router as conversations_router
from app.api.customers import router as customers_router
from app.api.exception_handlers import handle_service_error, handle_unexpected_error
from app.api.health import router as health_router
from app.api.messages import router as messages_router
from app.core.config import settings
from app.core.logging import install_uvicorn_log_filters
from app.services.exceptions import ServiceError

install_uvicorn_log_filters()

app = FastAPI(
    title=settings.APP_NAME,
    # Starlette's debug responses bypass the generic 500 handler.
    debug=False,
)


@app.middleware("http")
async def require_loopback_peer(request: Request, call_next):
    peer = request.client
    if peer is not None:
        try:
            address = ip_address(peer.host)
        except ValueError:
            pass
        else:
            if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
                address = address.ipv4_mapped
            if address.is_loopback:
                return await call_next(request)

    return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": "Forbidden"})


app.add_exception_handler(ServiceError, handle_service_error)
app.add_exception_handler(Exception, handle_unexpected_error)

app.include_router(health_router)
app.include_router(customers_router, prefix="/api/v1")
app.include_router(conversations_router, prefix="/api/v1")
app.include_router(chat_router, prefix="/api/v1")
app.include_router(messages_router, prefix="/api/v1")
app.include_router(calls_router, prefix="/api/v1")
