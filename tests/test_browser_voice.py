import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from app.api.browser import PROTOCOL
from app.api.dependencies import get_account
from app.main import app


ORIGIN = "http://127.0.0.1:8000"
SOCKET = "ws://127.0.0.1:8000/ws/v1/browser"


def test_browser_page_and_single_use_ticket(monkeypatch):
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000)) as client:
        page = client.get("/voice")
        assert page.status_code == 200
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert client.get("/voice/assets/client.mjs").status_code == 200
        assert client.post("/api/v1/browser/signaling-ticket", headers={"Origin": ORIGIN}).status_code == 401
        monkeypatch.setitem(app.dependency_overrides, get_account, lambda: "operator")
        path = "/api/v1/browser/signaling-ticket"
        assert client.post(path, headers={"Origin": "https://elsewhere.test"}).status_code == 403
        issued = client.post(path, headers={"Origin": ORIGIN})
        assert issued.headers["cache-control"] == "no-store"
        assert "set-cookie" not in issued.headers
        protocols = [PROTOCOL, issued.json()["ticket"]]
        for origin, expected in (("https://elsewhere.test", 403), (None, 403)):
            with pytest.raises(WebSocketDenialResponse) as denied:
                with client.websocket_connect(
                    SOCKET, headers={"Origin": origin} if origin else {},
                    subprotocols=protocols,
                ):
                    pytest.fail("Invalid origin accepted")
            assert denied.value.status_code == expected
        with client.websocket_connect(
            SOCKET, headers={"Origin": ORIGIN}, subprotocols=protocols
        ) as socket:
            assert socket.accepted_subprotocol == PROTOCOL
            assert socket.receive_json() == {"type": "signaling.ready"}
        with pytest.raises(WebSocketDenialResponse) as denied:
            with client.websocket_connect(
                SOCKET, headers={"Origin": ORIGIN}, subprotocols=protocols
            ):
                pytest.fail("Ticket replay accepted")
        assert denied.value.status_code == 401


def test_ticket_expiry(monkeypatch):
    from app.api import browser

    monkeypatch.setattr(browser, "monotonic", lambda: 0)
    tickets = browser.BrowserTickets()
    ticket = tickets.issue(7, ORIGIN)
    monkeypatch.setattr(browser, "monotonic", lambda: browser.TICKET_SECONDS)
    with pytest.raises(browser.HTTPException) as expired:
        tickets.redeem(ticket, ORIGIN)
    assert expired.value.status_code == 401


def test_new_ticket_replaces_only_the_same_accounts_ticket():
    from app.api.browser import BrowserTickets, HTTPException

    tickets = BrowserTickets()
    first = tickets.issue(1, ORIGIN)
    other = tickets.issue(2, ORIGIN)
    latest = tickets.issue(1, ORIGIN)
    with pytest.raises(HTTPException):
        tickets.redeem(first, ORIGIN)
    assert tickets.redeem(other, ORIGIN) == 2
    assert tickets.redeem(latest, ORIGIN) == 1
