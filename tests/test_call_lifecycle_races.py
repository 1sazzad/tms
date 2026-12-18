import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.orm import sessionmaker
from starlette.websockets import WebSocketState

from app.api.signaling import Peer, SignalingHub
from app.schemas.signaling import CallCommand
from app.services import call, conversation, customer
from app.services.exceptions import ConflictError, NotFoundError


@pytest.fixture
def voice(migrated_engine):
    sessions = sessionmaker(migrated_engine, expire_on_commit=False)
    with sessions() as db:
        owner = customer.create_customer(db, name="Owner")
        customer.set_voice_preferences(db, owner.id, voice_consent=True, voice_opt_out=False)
        context = conversation.create_conversation(db, channel="voice", customer_id=owner.id)
    return sessions, context.id, owner.id


def read_terminal(sessions, conversation_id):
    with sessions() as db:
        record = call.get_call(db, conversation_id)
        context = conversation.get_conversation(db, conversation_id)
        return record.status, record.started_at, record.ended_at, context.ended_at


def test_connect_requires_acceptance_and_current_media_readiness(voice):
    sessions, conversation_id, _ = voice
    with sessions() as db:
        call.create_call(db, conversation_id=conversation_id, direction="incoming", ring_immediately=True)
        for accepted, ready in ((False, True), (True, False)):
            with pytest.raises(ConflictError):
                call.connect_call(db, conversation_id, accepted=accepted, media_ready=lambda: ready)
            assert call.get_call(db, conversation_id).started_at is None
        assert call.connect_call(
            db, conversation_id, accepted=True, media_ready=lambda: True
        ).status == "connected"
        assert call.finish_call(db, conversation_id, status="cancelled").status == "completed"


def test_concurrent_terminal_writers_commit_only_one_outcome(voice, monkeypatch):
    sessions, conversation_id, _ = voice
    with sessions() as db:
        call.create_call(db, conversation_id=conversation_id, direction="incoming", ring_immediately=True)
    written = Mock(wraps=call.conversation_repo.finish_conversation)
    monkeypatch.setattr(call.conversation_repo, "finish_conversation", written)
    ready = Barrier(2, timeout=3)

    def finish(status):
        with sessions() as db:
            ready.wait()
            record = call.finish_call(db, conversation_id, status=status)
            return record.status, record.ended_at

    with ThreadPoolExecutor(max_workers=2) as workers:
        cancelled = workers.submit(finish, "cancelled")
        failed = workers.submit(finish, "failed")
        assert cancelled.result(timeout=5) == failed.result(timeout=5)
    written.assert_called_once()
    status, _, call_end, conversation_end = read_terminal(sessions, conversation_id)
    assert status in {"cancelled", "failed"}
    assert call_end is not None and call_end == conversation_end


def test_independent_conversation_finish_cannot_overtake_call_creation(voice):
    sessions, conversation_id, _ = voice
    ready = Barrier(2, timeout=3)

    def start():
        with sessions() as db:
            ready.wait()
            try:
                call.create_call(
                    db, conversation_id=conversation_id, direction="incoming", ring_immediately=True
                )
            except ConflictError:
                return False
            return True

    def finish():
        with sessions() as db:
            ready.wait()
            try:
                conversation.finish_conversation(db, conversation_id)
            except ConflictError:
                return False
            return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        started = workers.submit(start)
        finished = workers.submit(finish)
        assert started.result(timeout=5) != finished.result(timeout=5)
    with sessions() as db:
        context = conversation.get_conversation(db, conversation_id)
        if started.result():
            assert context.status == "active"
            assert call.get_call(db, conversation_id).status == "ringing"
        else:
            assert context.status == "completed"
            with pytest.raises(NotFoundError):
                call.get_call(db, conversation_id)


def make_peer(account, db):
    socket = Mock(application_state=WebSocketState.CONNECTED, send_json=AsyncMock())
    return Peer(account, socket, db)


async def send(hub, peer, event, conversation_id):
    await hub.handle(peer, CallCommand(type=event, conversation_id=conversation_id))


def events(peer):
    return [invocation.args[0]["type"] for invocation in peer.socket.send_json.await_args_list]


@pytest.mark.parametrize(("trigger", "event", "status"), [
    ("hangup", "call.ended", "cancelled"),
    ("revocation", "call.revoked", "cancelled"),
    ("timeout", "call.timeout", "cancelled"),
    ("transport failure", "call.failed", "failed"),
])
def test_terminal_races_with_media_activation(voice, monkeypatch, trigger, event, status):
    async def exercise():
        sessions, conversation_id, owner_id = voice
        hub = SignalingHub()
        started, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        media = Mock(
            state="connected", voice=None,
            close_transport=AsyncMock(), close=AsyncMock(),
        )
        if trigger == "transport failure":
            media.close_transport.side_effect = OSError("transport already failed")

        async def prepare(_session):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                raise

        monkeypatch.setattr(hub, "prepare_voice", prepare)
        persisted = Mock(wraps=call.conversation_repo.finish_conversation)
        monkeypatch.setattr(call.conversation_repo, "finish_conversation", persisted)
        with sessions() as customer_db, sessions() as operator_db:
            owner = make_peer(owner_id, customer_db)
            operator = make_peer("operator", operator_db)
            hub.peers = {owner_id: owner, "operator": operator}
            await send(hub, owner, "call.start", conversation_id)
            await send(hub, operator, "call.accept", conversation_id)
            active = hub.active
            active.media = media
            active.transport_changed.set()
            await asyncio.wait_for(started.wait(), timeout=2)
            assert read_terminal(sessions, conversation_id)[:2] == ("ringing", None)

            if trigger == "revocation":
                active.revoked.set()
            elif trigger == "timeout":
                active.deadline = monotonic() - 1
                active.transport_changed.set()
            elif trigger == "transport failure":
                media.state = "failed"
                active.transport_changed.set()

            settling = None
            if trigger in {"hangup", "revocation"}:
                settling = asyncio.create_task(send(hub, owner, "call.end", conversation_id))
            duplicate = None
            try:
                await asyncio.wait_for(active.terminal.wait(), timeout=2)
                await asyncio.wait_for(cancelled.wait(), timeout=2)
                duplicate = asyncio.create_task(hub.finish(active, "call.failed"))
                assert hub.active is active
                assert active.terminal_event == event
                assert read_terminal(sessions, conversation_id)[:2] == (status, None)
                assert all("call.connected" not in events(peer) for peer in (owner, operator))
            finally:
                release.set()
                await asyncio.wait_for(asyncio.shield(active.finalizer), timeout=2)
                for task in (settling, duplicate):
                    if task is not None:
                        await task
            media.stop_media.assert_called_once()
            media.close_transport.assert_awaited_once()
            media.close.assert_awaited_once()
            persisted.assert_called_once()
            assert hub.active is None
            assert all(events(peer).count(event) == 1 for peer in (owner, operator))

    asyncio.run(exercise())


def test_rejection_finishes_once_when_its_waiter_is_cancelled(voice):
    async def exercise():
        sessions, conversation_id, owner_id = voice
        hub = SignalingHub()
        closing, release = asyncio.Event(), asyncio.Event()

        async def close_transport():
            closing.set()
            await release.wait()

        media = Mock(close_transport=AsyncMock(side_effect=close_transport), close=AsyncMock())
        with sessions() as customer_db, sessions() as operator_db:
            owner = make_peer(owner_id, customer_db)
            operator = make_peer("operator", operator_db)
            hub.peers = {owner_id: owner, "operator": operator}
            await send(hub, owner, "call.start", conversation_id)
            active = hub.active
            active.media = media
            rejection = asyncio.create_task(send(hub, operator, "call.reject", conversation_id))
            await asyncio.wait_for(closing.wait(), timeout=2)
            assert read_terminal(sessions, conversation_id)[0] == "cancelled"
            rejection.cancel()
            with pytest.raises(asyncio.CancelledError):
                await rejection
            try:
                duplicate = asyncio.create_task(send(hub, owner, "call.end", conversation_id))
                assert not active.finalizer.done()
            finally:
                release.set()
            await asyncio.wait_for(duplicate, timeout=2)
            assert events(owner).count("call.rejected") == 1
            assert "call.ended" not in events(owner)
            assert read_terminal(sessions, conversation_id)[0] == "cancelled"
            media.stop_media.assert_called_once()
            media.close.assert_awaited_once()

    asyncio.run(exercise())
