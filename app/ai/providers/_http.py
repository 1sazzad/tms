import asyncio
import logging
import zlib
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

import httpcore
import httpx

from app.ai.exceptions import (
    LLMConfigurationError,
    LLMInvalidResponseError,
    LLMTimeoutError,
    LLMUnavailableError,
)

_in_provider_request = ContextVar("in_provider_request", default=False)
_MAX_RESPONSE_BYTES = 1024 * 1024
logger = logging.getLogger(__name__)
_failure_categories = {
    LLMConfigurationError: "configuration",
    LLMInvalidResponseError: "invalid_response",
    LLMTimeoutError: "timeout",
    LLMUnavailableError: "unavailable",
}


def _allow_http_log(_record: logging.LogRecord) -> bool:
    return not _in_provider_request.get()


# HTTPX logs reason phrases. HTTP/1.1 debug traces can include upstream headers
# and transport errors. Suppress these records only during provider calls.
for _logger_name in ("httpx", "httpcore.connection", "httpcore.http11"):
    logging.getLogger(_logger_name).addFilter(_allow_http_log)


async def post_json(
    url: str,
    body: dict,
    *,
    provider: str,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None,
    headers: dict[str, str] | None = None,
    preflight: Callable[[httpx.AsyncClient], Awaitable[None]] | None = None,
) -> httpx.Response:
    log_token = _in_provider_request.set(True)
    verification_pending = preflight is not None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        async with asyncio.timeout_at(deadline):
            if transport is None:
                transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
            async with httpx.AsyncClient(
                transport=transport,
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                if preflight is not None:
                    await preflight(client)
                    if loop.time() >= deadline:
                        raise TimeoutError
                    verification_pending = False
                return await read_response(client, "POST", url, headers=headers, body=body)
    except (TimeoutError, httpx.TimeoutException, httpcore.TimeoutException):
        error = LLMTimeoutError(f"{provider} inference timed out")
    except httpcore.ConnectionNotAvailable:
        error = LLMUnavailableError(f"{provider} verification connection is unavailable")
    except (httpx.ProtocolError, httpcore.ProtocolError):
        error = LLMInvalidResponseError(f"{provider} returned an HTTP protocol error")
    except (httpx.DecodingError, zlib.error):
        error = LLMInvalidResponseError(f"{provider} returned an unreadable response")
    except (LLMConfigurationError, LLMInvalidResponseError, LLMTimeoutError, LLMUnavailableError) as exc:
        error = exc
    except UnicodeEncodeError:
        error = LLMInvalidResponseError(f"{provider} requires valid Unicode text")
    except httpx.InvalidURL:
        if not verification_pending:
            raise
        error = LLMConfigurationError(f"{provider} verification URL is invalid")
    except (httpx.RequestError, httpcore.NetworkError):
        error = LLMUnavailableError(f"{provider} could not be reached")
    finally:
        _in_provider_request.reset(log_token)
    logger.warning(
        "Provider request failed provider=%s stage=%s category=%s",
        provider,
        "security_preflight" if verification_pending else "inference",
        _failure_categories.get(type(error), "unexpected"),
    )
    raise error


async def read_response(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict | None = None,
) -> httpx.Response:
    request_headers = httpx.Headers(headers)
    request_headers["Accept-Encoding"] = "gzip, deflate"
    async with client.stream(method, url, headers=request_headers, json=body) as response:
        content = await _read_limited_body(response)
        return httpx.Response(response.status_code, content=content)


async def _read_limited_body(response: httpx.Response) -> bytes:
    if response.is_stream_consumed:
        # Injected transports can return an already buffered, decoded response.
        if len(response.content) > _MAX_RESPONSE_BYTES:
            raise LLMInvalidResponseError("Provider response exceeds the 1 MiB limit")
        return response.content

    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding == "gzip":
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        decoder = zlib.decompressobj()
    elif encoding == "identity":
        decoder = None
    else:
        raise LLMInvalidResponseError("Provider returned an unsupported content encoding")

    content = bytearray()
    async for chunk in response.aiter_raw():
        remaining = _MAX_RESPONSE_BYTES - len(content)
        if decoder is not None:
            # Request one extra byte to detect overflow without inflating the
            # entire chunk, even when a small input expands substantially.
            chunk = decoder.decompress(chunk, max_length=remaining + 1)
        if len(chunk) > remaining:
            raise LLMInvalidResponseError("Provider response exceeds the 1 MiB limit")
        if decoder is not None and decoder.unused_data:
            raise LLMInvalidResponseError("Provider returned an invalid compressed response")
        content.extend(chunk)
    if decoder is not None and not decoder.eof:
        raise LLMInvalidResponseError("Provider returned an incomplete compressed response")
    return bytes(content)


def json_object(response: httpx.Response) -> dict:
    try:
        payload = response.json()
    except (ValueError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}
