import runpy
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest
import uvicorn

from app.db import session
from app.main import app
from app.schemas.signaling import MAX_SIGNAL_BYTES
from app.services import customer


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_loopback_peer_can_access_health_and_docs(address):
    with TestClient(app, client=(address, 50000)) as client:
        health = client.get("/health", headers={"X-Forwarded-For": "203.0.113.8"})
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200


@pytest.mark.parametrize("address", ["203.0.113.8", "2001:db8::8", "invalid"])
def test_non_loopback_peer_cannot_access_health_or_docs(address):
    with TestClient(app, client=(address, 50000)) as client:
        for path in ("/health", "/docs", "/redoc", "/openapi.json"):
            response = client.get(path)
            assert response.status_code == 403
            assert response.json() == {"detail": "Forbidden"}


def test_missing_peer_is_rejected():
    async def without_client(scope, receive, send):
        scope.pop("client", None)
        await app(scope, receive, send)

    with TestClient(without_client, client=("127.0.0.1", 50000)) as client:
        assert client.get("/health").status_code == 403


def test_spoofed_forwarded_headers_cannot_reach_business_service(monkeypatch):
    create_customer = Mock(side_effect=AssertionError("Business service must not be called"))
    open_session = Mock(side_effect=AssertionError("Database session must not be opened"))
    monkeypatch.setattr(customer, "create_customer", create_customer)
    monkeypatch.setattr(session, "SessionLocal", open_session)

    with TestClient(app, client=("203.0.113.8", 50000)) as client:
        response = client.post(
            "/api/v1/customers",
            json={"name": "Test customer"},
            headers={
                "Forwarded": "for=127.0.0.1",
                "X-Forwarded-For": "127.0.0.1",
                "X-Real-IP": "127.0.0.1",
            },
        )

    assert response.status_code == 403
    create_customer.assert_not_called()
    open_session.assert_not_called()


def test_supported_startup_binds_loopback_and_disables_proxy_headers(monkeypatch):
    run = Mock()
    monkeypatch.setattr(uvicorn, "run", run)

    runpy.run_module("app", run_name="__main__")

    run.assert_called_once_with(
        "app.main:app", host="127.0.0.1", proxy_headers=False,
        ws="wsproto", ws_max_size=MAX_SIGNAL_BYTES, workers=1,
    )
