import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock

from sqlalchemy.orm import Session

from app.models.customer import Customer
from app.services.exceptions import ConflictError


_lock = Lock()
_listeners: dict[int, dict[asyncio.Event, asyncio.AbstractEventLoop]] = {}


class VoicePermissionError(ConflictError):
    """The customer has not granted voice permission or has opted out."""


def require_permission(db: Session, customer_id: int | None) -> None:
    if customer_id is None:
        raise VoicePermissionError("Customer voice permission is required")
    customer = db.get(Customer, customer_id, populate_existing=True)
    if customer is None or not customer.voice_consent or customer.voice_opt_out:
        raise VoicePermissionError("Customer voice permission is required")


@contextmanager
def watch_revocation(customer_id: int) -> Iterator[asyncio.Event]:
    """Subscribe before checking permission and stop the session when the event is set."""
    event = asyncio.Event()
    loop = asyncio.get_running_loop()
    with _lock:
        _listeners.setdefault(customer_id, {})[event] = loop
    try:
        yield event
    finally:
        with _lock:
            listeners = _listeners[customer_id]
            del listeners[event]
            if not listeners:
                del _listeners[customer_id]


def notify_revocation(customer_id: int) -> None:
    with _lock:
        for event, loop in _listeners.get(customer_id, {}).items():
            loop.call_soon_threadsafe(event.set)
