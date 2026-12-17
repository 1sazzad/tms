import asyncio
import importlib
import logging
from pathlib import Path
import socket
import subprocess
import sys

from fastapi import Request
import httpx
import pytest
from sqlalchemy.exc import StatementError
import uvicorn


async def _request_live_server(startup_mode):
    application = "app.main:app"
    if startup_mode == "preloaded":
        from app import main
        from app.core.logging import install_uvicorn_log_filters

        importlib.reload(main)
        error_logger = logging.getLogger("uvicorn.error")
        access_logger = logging.getLogger("uvicorn.access")
        filters_before = (tuple(error_logger.filters), tuple(access_logger.filters))
        install_uvicorn_log_filters()
        assert filters_before == (tuple(error_logger.filters), tuple(access_logger.filters))
        application = main.app

    config = uvicorn.Config(application, http="h11", use_colors=False, proxy_headers=False)
    config.load()

    async def fail_with_sensitive_data(request: Request):
        try:
            raise ValueError("synthetic-chain-secret")
        except ValueError as cause:
            raise StatementError(
                "synthetic-exception-secret",
                "INSERT INTO logging_probe VALUES (?)",
                (
                    "synthetic-sql-parameter",
                    await request.body(),
                    request.headers["authorization"],
                    request.query_params["token"],
                ),
                cause,
            ) from cause

    from app.main import app

    app.add_api_route("/logging-probe", fail_with_sensitive_data, methods=["POST"])
    server = uvicorn.Server(config)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server_task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if server_task.done():
                    await server_task
                    raise RuntimeError("Uvicorn exited before starting")
                await asyncio.sleep(0.01)
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.post(
                    f"http://127.0.0.1:{port}/logging-probe",
                    params={"token": "synthetic-query-secret"},
                    content="synthetic-body-secret",
                    headers={"Authorization": "Bearer synthetic-header-secret"},
                )
            assert response.status_code == 500
            assert response.json() == {"detail": "Internal server error"}
        finally:
            server.should_exit = True
            await server_task


@pytest.mark.parametrize("startup_mode", ["import-string", "preloaded"])
def test_uvicorn_sanitizes_server_and_access_logs(startup_mode):
    # Default Uvicorn logging changes global handlers. Isolate it in a subprocess.
    test_file = Path(__file__).resolve()
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import asyncio, runpy, sys; "
            "asyncio.run(runpy.run_path(sys.argv[1])['_request_live_server'](sys.argv[2]))",
            str(test_file),
            startup_mode,
        ],
        cwd=test_file.parents[1],
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "POST /logging-probe HTTP/1.1" in result.stdout
    assert "500 Internal Server Error" in result.stdout
    assert "Uvicorn exception: StatementError" in result.stderr
    assert "fail_with_sensitive_data:" in result.stderr
    for secret in (
        "?token=",
        "synthetic-query-secret",
        "synthetic-body-secret",
        "synthetic-header-secret",
        "synthetic-sql-parameter",
        "synthetic-exception-secret",
        "synthetic-chain-secret",
        "INSERT INTO logging_probe",
    ):
        assert secret not in output
