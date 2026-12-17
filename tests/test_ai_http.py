import asyncio
import gzip
import json
import zlib

import httpx
import pytest

from app.ai.exceptions import LLMConfigurationError, LLMInvalidResponseError, LLMTimeoutError
from app.ai.orchestrator import AIOrchestrator
from app.ai.providers.gemini import GeminiProvider
from app.ai.providers.ollama import OllamaProvider
from app.ai.types import LLMMessage, LLMRequest, LLMResponse, LLMResponseMetadata
from app.core.config import Settings

LIMIT = 1024 * 1024
KEY = "synthetic-private-key"
PROMPT = "synthetic-private-prompt"
REQUEST = LLMRequest((LLMMessage("user", PROMPT),))


class TrackedStream(httpx.AsyncByteStream):
    def __init__(self, chunks=(), *, entered=None):
        self.chunks = chunks
        self.entered = entered
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.entered is not None:
            self.entered.set()
            await asyncio.Future()

    async def aclose(self):
        await asyncio.sleep(0)
        self.closed = True


class StubOllama:
    def __init__(self):
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        return LLMResponse("Local reply")


def settings_for(**overrides):
    return Settings(_env_file=None, AI_CLOUD_ENABLED=True, GEMINI_API_KEY=KEY, **overrides)


def orchestrator_for(respond):
    settings = settings_for()
    ollama = StubOllama()
    gemini = GeminiProvider(settings, transport=httpx.MockTransport(respond))
    return AIOrchestrator(settings, gemini=gemini, ollama=ollama), ollama


@pytest.mark.parametrize("error", [httpx.LocalProtocolError, httpx.RemoteProtocolError])
def test_protocol_error_is_terminal_without_ollama_fallback(error):
    def respond(request):
        raise error(f"Malformed HTTP: {KEY} {PROMPT}", request=request)

    orchestrator, ollama = orchestrator_for(respond)
    with pytest.raises(LLMInvalidResponseError, match="HTTP protocol error") as caught:
        asyncio.run(orchestrator.generate(REQUEST))
    assert ollama.calls == 0
    assert KEY not in str(caught.value)
    assert PROMPT not in str(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.parametrize("failure", [429, 503, httpx.ConnectError, httpx.ReadTimeout])
def test_legitimate_transient_failures_still_fall_back(failure):
    stream = TrackedStream([b"{}"])

    def respond(request):
        if isinstance(failure, int):
            return httpx.Response(failure, stream=stream)
        raise failure("Synthetic transient failure", request=request)

    orchestrator, ollama = orchestrator_for(respond)
    assert asyncio.run(orchestrator.generate(REQUEST)) == LLMResponse(
        "Local reply", LLMResponseMetadata("ollama")
    )
    assert ollama.calls == 1
    if isinstance(failure, int):
        assert stream.closed


@pytest.mark.parametrize("status", [200, 429, 503])
@pytest.mark.parametrize("encoding", ["identity", "chunked", "gzip", "deflate"])
def test_oversized_responses_are_terminal_and_closed(status, encoding):
    data = b"x" * (LIMIT + 1)
    headers = {}
    if encoding == "chunked":
        chunks = [data[: LIMIT // 2], data[LIMIT // 2 :]]
        headers["Transfer-Encoding"] = "chunked"
    elif encoding in ("gzip", "deflate"):
        compress = gzip.compress if encoding == "gzip" else zlib.compress
        wire = compress(data)
        assert len(wire) < LIMIT
        chunks = [wire]
        headers.update({"Content-Encoding": encoding, "Content-Length": str(len(wire))})
    else:
        chunks = [data]
        headers["Content-Length"] = str(len(data))
    stream = TrackedStream(chunks)
    orchestrator, ollama = orchestrator_for(
        lambda request: httpx.Response(status, headers=headers, stream=stream)
    )

    with pytest.raises(LLMInvalidResponseError, match="exceeds the 1 MiB limit"):
        asyncio.run(orchestrator.generate(REQUEST))
    assert ollama.calls == 0
    assert stream.closed


@pytest.mark.parametrize("encoding", ["identity", "gzip", "deflate"])
def test_response_at_decoded_limit_succeeds(encoding):
    data = json.dumps({
        "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "Reply"}]}}]
    }).encode()
    data = data.ljust(LIMIT)
    if encoding != "identity":
        compress = gzip.compress if encoding == "gzip" else zlib.compress
        data = compress(data)
    stream = TrackedStream([data[: len(data) // 2], data[len(data) // 2 :]])
    orchestrator, ollama = orchestrator_for(
        lambda request: httpx.Response(200, headers={"Content-Encoding": encoding}, stream=stream)
    )

    assert asyncio.run(orchestrator.generate(REQUEST)).content == "Reply"
    assert ollama.calls == 0
    assert stream.closed


def test_incomplete_gzip_response_is_closed_and_rejected():
    stream = TrackedStream([gzip.compress(b'{"candidates": []}')[:-1]])
    orchestrator, ollama = orchestrator_for(
        lambda request: httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=stream)
    )
    with pytest.raises(LLMInvalidResponseError, match="incomplete compressed response"):
        asyncio.run(orchestrator.generate(REQUEST))
    assert stream.closed
    assert ollama.calls == 0


@pytest.mark.parametrize("verification_path", ["/api/status", "/api/show"])
def test_ollama_verification_responses_share_limit(verification_path):
    stream = TrackedStream([gzip.compress(b"x" * (LIMIT + 1))])
    paths = []

    def respond(request):
        paths.append(request.url.path)
        assert PROMPT.encode() not in request.content
        assert "x-goog-api-key" not in request.headers
        if request.url.path == verification_path:
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=stream)
        assert request.url.path == "/api/status"
        return httpx.Response(200, json={"cloud": {"disabled": True, "source": "env"}})

    provider = OllamaProvider(settings_for(), transport=httpx.MockTransport(respond))
    with pytest.raises(LLMConfigurationError, match="local-only verification failed"):
        asyncio.run(provider.generate(REQUEST))
    assert paths[-1] == verification_path
    assert "/api/chat" not in paths
    assert stream.closed


@pytest.mark.parametrize("cancel", [True, False])
def test_stream_closes_on_cancellation_and_timeout(cancel):
    async def run():
        entered = asyncio.Event()
        stream = TrackedStream([b"{"], entered=entered)
        provider = GeminiProvider(
            settings_for(GEMINI_TIMEOUT_SECONDS=5 if cancel else 0.05),
            transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=stream)),
        )
        task = asyncio.create_task(provider.generate(REQUEST))
        await asyncio.wait_for(entered.wait(), timeout=1)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else LLMTimeoutError):
            await task
        assert stream.closed

    asyncio.run(run())
