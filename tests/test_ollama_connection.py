import asyncio
import json
from contextlib import suppress

import h11
import httpx
import pytest

from app.ai.exceptions import LLMConfigurationError
from app.ai.providers.ollama import OllamaProvider
from app.ai.types import LLMMessage, LLMRequest, LLMResponse
from app.core.config import Settings

PROMPT = "Synthetic loopback prompt"
REQUEST = LLMRequest((LLMMessage("user", PROMPT),))
STATUS = b"/api/status"
SHOW = b"/api/show"
CHAT = b"/api/chat"
PAYLOADS = {
    STATUS: {"cloud": {"disabled": True, "source": "env"}},
    SHOW: {"model_info": {"general.architecture": "qwen2"}},
    CHAT: {
        "message": {"role": "assistant", "content": "Synthetic reply"},
        "done": True,
        "done_reason": "stop",
    },
}


class LoopbackServer:
    def __init__(self, *, close_after=None, before_response=None, payloads=PAYLOADS):
        self.close_after = close_after
        self.before_response = before_response
        self.payloads = payloads
        self.connections = []
        self.writers = set()
        self.tasks = set()
        self.disconnected = asyncio.Event()
        self.received = bytearray()

    async def start(self, port=0):
        self.server = await asyncio.start_server(
            self.handle, "127.0.0.1", port, reuse_address=True
        )
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop_listening(self):
        self.server.close()
        await self.server.wait_closed()

    async def close(self):
        await self.stop_listening()
        for writer in self.writers:
            writer.close()
        if self.tasks:
            await asyncio.wait_for(asyncio.gather(*self.tasks), timeout=5)

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        self.writers.add(writer)
        requests = []
        self.connections.append(requests)
        protocol = h11.Connection(h11.SERVER)
        try:
            while True:
                event = protocol.next_event()
                if event is h11.NEED_DATA:
                    data = await reader.read(65536)
                    self.received.extend(data)
                    protocol.receive_data(data)
                elif isinstance(event, h11.ConnectionClosed):
                    return
                elif isinstance(event, h11.Request):
                    target = event.target
                    body = bytearray()
                elif isinstance(event, h11.Data):
                    body.extend(event.data)
                elif isinstance(event, h11.EndOfMessage):
                    requests.append((target, bytes(body)))
                    if self.before_response is not None:
                        await self.before_response(target, reader)
                    payload = json.dumps(self.payloads.get(target, {})).encode()
                    headers = [(b"content-length", str(len(payload)).encode())]
                    if target == self.close_after:
                        headers.append((b"connection", b"close"))
                    writer.write(protocol.send(h11.Response(status_code=200, headers=headers)))
                    writer.write(protocol.send(h11.Data(data=payload)))
                    writer.write(protocol.send(h11.EndOfMessage()))
                    await writer.drain()
                    if target == self.close_after:
                        return
                    protocol.start_next_cycle()
        except ConnectionError:
            pass
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
            self.writers.remove(writer)
            self.tasks.remove(task)
            self.disconnected.set()


def provider_for(server):
    settings = Settings(
        _env_file=None, OLLAMA_BASE_URL=f"http://127.0.0.1:{server.port}",
        OLLAMA_TIMEOUT_SECONDS=5,
    )
    return OllamaProvider(settings)


def test_ollama_reuses_one_tcp_connection_and_closes_it():
    async def run():
        server = LoopbackServer()
        await server.start()
        try:
            assert await provider_for(server).generate(REQUEST) == LLMResponse("Synthetic reply")
            await asyncio.wait_for(server.disconnected.wait(), timeout=5)
            assert len(server.connections) == 1
            assert [target for target, _ in server.connections[0]] == [STATUS, SHOW, CHAT]
            assert json.loads(server.connections[0][-1][1])["messages"] == [
                {"role": "user", "content": PROMPT}
            ]
        finally:
            await server.close()

    asyncio.run(run())


@pytest.mark.parametrize("close_after", [STATUS, SHOW])
def test_ollama_does_not_reconnect_after_verification_response_closes(close_after):
    async def run():
        server = LoopbackServer(close_after=close_after)
        await server.start()
        try:
            reason = (
                "local-only verification failed" if close_after == STATUS
                else "verification connection"
            )
            with pytest.raises(LLMConfigurationError, match=reason):
                await provider_for(server).generate(REQUEST)
            await asyncio.wait_for(server.disconnected.wait(), timeout=5)
            expected = [STATUS] if close_after == STATUS else [STATUS, SHOW]
            assert [[target for target, _ in requests] for requests in server.connections] == [expected]
            assert PROMPT.encode() not in server.received
        finally:
            await server.close()

    asyncio.run(run())


def test_replacement_listener_receives_no_prompt():
    async def run():
        enabled_status = {"cloud": {"disabled": False, "source": "none"}}
        replacement = LoopbackServer(payloads={**PAYLOADS, STATUS: enabled_status})
        replaced = asyncio.Event()

        async def replace_before_model_response(target, reader):
            if target == SHOW:
                await original.stop_listening()
                await replacement.start(original.port)
                replaced.set()

        original = LoopbackServer(close_after=SHOW, before_response=replace_before_model_response)
        await original.start()
        try:
            with pytest.raises(LLMConfigurationError, match="verification connection"):
                await provider_for(original).generate(REQUEST)
            assert replaced.is_set()
            # Confirm the replacement accepts traffic. Its only request must
            # be this prompt-free probe, after the provider call has finished.
            async with httpx.AsyncClient(trust_env=False) as client:
                status = await client.get(f"http://127.0.0.1:{replacement.port}/api/status")
            assert status.status_code == 200
            assert status.json() == enabled_status
            await asyncio.wait_for(replacement.disconnected.wait(), timeout=5)
            assert replacement.connections == [[(STATUS, b"")]]
            assert PROMPT.encode() not in replacement.received
        finally:
            await original.close()
            if replaced.is_set():
                await replacement.close()

    asyncio.run(run())


def test_ollama_cancellation_closes_connection_during_chat():
    async def run():
        chat_received = asyncio.Event()

        async def wait_for_disconnect(target, reader):
            if target == CHAT:
                chat_received.set()
                assert await reader.read() == b""
                raise ConnectionResetError

        server = LoopbackServer(before_response=wait_for_disconnect)
        await server.start()
        task = asyncio.create_task(provider_for(server).generate(REQUEST))
        try:
            await asyncio.wait_for(chat_received.wait(), timeout=5)
        finally:
            task.cancel()
            try:
                with pytest.raises(asyncio.CancelledError):
                    await task
                await asyncio.wait_for(server.disconnected.wait(), timeout=5)
            finally:
                await server.close()
        assert len(server.connections) == 1

    asyncio.run(run())


def test_ollama_rejects_an_injected_connection_pool():
    settings = Settings(_env_file=None)
    transport = httpx.AsyncHTTPTransport()
    try:
        with pytest.raises(LLMConfigurationError, match="single-connection transport"):
            OllamaProvider(settings, transport=transport)
    finally:
        asyncio.run(transport.aclose())
