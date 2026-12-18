from pathlib import Path
from re import fullmatch
from secrets import token_urlsafe
from time import monotonic
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse

from app.api.dependencies import CurrentAccount, DatabaseSession, is_loopback
from app.api.signaling import serve_signaling
from app.core.config import Account


router = APIRouter()
ASSETS = Path(__file__).resolve().parents[1] / "browser"
PROTOCOL = "tms.voice.v1"
TICKET_SECONDS = 30
MAX_TICKETS = 128


class BrowserTickets:
    def __init__(self):
        self.pending: dict[str, tuple[Account, str, float]] = {}

    def issue(self, account: Account, origin: str) -> str:
        now = monotonic()
        self.pending = {
            key: entry for key, entry in self.pending.items()
            if entry[2] > now and entry[0] != account
        }
        if len(self.pending) >= MAX_TICKETS:
            raise HTTPException(429, "Try connecting again shortly")
        ticket = token_urlsafe(32)
        self.pending[ticket] = (account, origin, now + TICKET_SECONDS)
        return ticket

    def redeem(self, ticket: str, origin: str) -> Account:
        entry = self.pending.get(ticket)
        if entry is None or entry[1] != origin or entry[2] <= monotonic():
            raise HTTPException(401, "Invalid signaling ticket")
        del self.pending[ticket]
        return entry[0]


def browser_origin(connection: Request | WebSocket) -> str:
    values = connection.headers.getlist("origin")
    host = connection.headers.get("host")
    if not is_loopback(connection) or len(values) != 1 or not valid_host(host):
        raise HTTPException(403, "Forbidden origin")
    origin = values[0]
    if origin == f"https://{host}":
        return origin
    if origin == f"http://{host}" and urlsplit(origin).hostname in {"localhost", "127.0.0.1", "::1"}:
        return origin
    raise HTTPException(403, "Forbidden origin")


def valid_host(host: str | None) -> bool:
    return host is not None and fullmatch(
        r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?", host
    ) is not None


@router.get("/voice", include_in_schema=False)
async def voice_page(request: Request):
    host = request.headers.get("host")
    if not valid_host(host):
        raise HTTPException(400, "Invalid host")
    return FileResponse(ASSETS / "index.html", headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "microphone=(self), camera=()",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            f"connect-src 'self' ws://{host} wss://{host}; "
            "media-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        ),
    })


@router.get("/voice/assets/{filename}", include_in_schema=False)
async def voice_asset(filename: str):
    if filename not in {"client.mjs", "styles.css"}:
        raise HTTPException(404, "Asset not found")
    media_type = "text/javascript" if filename.endswith(".mjs") else "text/css"
    return FileResponse(ASSETS / filename, media_type=media_type, headers={
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })


@router.post("/api/v1/browser/signaling-ticket")
async def signaling_ticket(request: Request, account: CurrentAccount):
    origin = browser_origin(request)
    ticket = request.app.state.browser_tickets.issue(account, origin)
    return JSONResponse({
        "ticket": ticket,
        "role": "operator" if account == "operator" else "customer",
        "customer_id": None if account == "operator" else account,
    }, headers={"Cache-Control": "no-store"})


@router.websocket("/ws/v1/browser")
async def browser_socket(websocket: WebSocket, db: DatabaseSession):
    origin = browser_origin(websocket)
    protocols = websocket.scope.get("subprotocols", [])
    if len(protocols) != 2 or protocols[0] != PROTOCOL:
        raise HTTPException(401, "Signaling ticket required")
    account = websocket.app.state.browser_tickets.redeem(protocols[1], origin)
    await serve_signaling(websocket, account, db, subprotocol=PROTOCOL)
