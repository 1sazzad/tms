import asyncio
import logging
import sqlite3
from time import monotonic
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from anyio import CancelScope
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from pydantic import ValidationError as PayloadError
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from app.api.dependencies import build_ai_service, check_conversation_access
from app.core.config import Account, settings
from app.schemas.signaling import (
    MAX_SIGNAL_BYTES,
    CallCommand,
    IceCandidate,
    SessionDescription,
    signal_adapter,
)
from app.services import call, conversation
from app.services.exceptions import ConflictError, NotFoundError, ServiceError, ValidationError
from app.services.voice_access import VoicePermissionError, watch_revocation

if TYPE_CHECKING:
    from app.voice.live import VoiceMedia
    from app.voice.peer import AudioPeer


MAX_SIGNAL_PEERS = 16
SETUP_TIMEOUT_SECONDS = 30
SEND_TIMEOUT_SECONDS = 3
logger = logging.getLogger(__name__)


@dataclass(eq=False)
class Peer:
    account: Account
    socket: WebSocket
    db: Session


@dataclass
class CallSession:
    conversation_id: int
    customer_id: int
    initiator: Peer
    recipient: Peer
    subscription: ExitStack
    revoked: asyncio.Event
    sessions: sessionmaker[Session]
    deadline: float = field(default_factory=lambda: monotonic() + SETUP_TIMEOUT_SECONDS)
    watcher: asyncio.Task | None = None
    activation: "asyncio.Task[VoiceMedia] | None" = None
    finalizer: asyncio.Task | None = None
    terminal_event: str | None = None
    terminal: asyncio.Event = field(default_factory=asyncio.Event)
    accepted: bool = False
    connected: bool = False
    media: "AudioPeer | None" = None
    transport_changed: asyncio.Event = field(default_factory=asyncio.Event)


class SignalingHub:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.peers: dict[Account, Peer] = {}
        self.active: CallSession | None = None

    async def attach(self, peer: Peer, *, subprotocol: str | None = None) -> None:
        async with self.lock:
            if peer.account in self.peers or len(self.peers) >= MAX_SIGNAL_PEERS:
                raise HTTPException(409, "Signaling connection limit reached")
            await peer.socket.accept(subprotocol=subprotocol)
            self.peers[peer.account] = peer
            await self.send(peer, {"type": "signaling.ready"})

    async def detach(self, peer: Peer) -> None:
        async with self.lock:
            if self.peers.get(peer.account) is not peer:
                return
            del self.peers[peer.account]
            session = self.active
            if session is not None and peer in (session.initiator, session.recipient):
                await self.finish(session, "call.ended", skip=peer)

    @staticmethod
    async def send(peer: Peer, payload: dict) -> bool:
        if peer.socket.application_state is not WebSocketState.CONNECTED:
            return False
        try:
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                await peer.socket.send_json(payload)
        except (WebSocketDisconnect, TimeoutError):
            return False
        return True

    async def notify(self, session: CallSession, event: str, *, skip: Peer | None = None) -> None:
        for peer in (session.initiator, session.recipient):
            if peer is not skip:
                await self.send(peer, {"type": event, "conversation_id": session.conversation_id})

    async def handle(self, peer: Peer, signal: CallCommand | SessionDescription | IceCandidate) -> None:
        async with self.lock:
            if isinstance(signal, CallCommand) and signal.type in {"call.start", "call.invite"}:
                await self.start(peer, signal)
                return
            session = self.active
            if (
                session is None
                or signal.conversation_id != session.conversation_id
                or peer not in (session.initiator, session.recipient)
            ):
                raise NotFoundError("Signaling session not found")
            if signal.type == "call.end":
                await self.finish(session, "call.ended")
                return
            if session.finalizer is not None:
                raise ConflictError("Call is ending")
            if session.revoked.is_set():
                await self.finish(session, "call.revoked")
                return
            if not session.connected and monotonic() >= session.deadline:
                await self.finish(session, "call.timeout")
                return
            if isinstance(signal, CallCommand):
                await self.respond(peer, session, signal)
            else:
                await self.negotiate(peer, session, signal)

    async def start(self, peer: Peer, signal: CallCommand) -> None:
        outgoing = signal.type == "call.invite"
        if outgoing != (peer.account == "operator"):
            raise HTTPException(403, "Call direction is outside your role")
        await run_in_threadpool(
            check_conversation_access, peer.db, peer.account, signal.conversation_id
        )
        customer_id = await run_in_threadpool(get_voice_customer, peer.db, signal.conversation_id)
        if self.active is not None:
            raise ConflictError("Another call is active")
        recipient = self.peers.get(customer_id if outgoing else "operator")
        if recipient is None:
            raise ConflictError("Call recipient is unavailable")

        with ExitStack() as stack:
            revoked = stack.enter_context(watch_revocation(customer_id))
            await run_in_threadpool(
                call.create_call,
                peer.db,
                conversation_id=signal.conversation_id,
                direction="outgoing" if outgoing else "incoming",
                ring_immediately=True,
            )
            # From this point cleanup owns the subscription and the persisted call.
            session = CallSession(
                signal.conversation_id, customer_id, peer, recipient, stack.pop_all(), revoked,
                sessionmaker(bind=peer.db.get_bind(), expire_on_commit=False),
            )
            self.active = session
        session.watcher = asyncio.create_task(self.watch(session))
        try:
            await self.require_permission(peer, session)
        except ConflictError:
            await self.finish(session, "call.revoked")
            return
        delivered = await self.send(recipient, {
            "type": "call.incoming",
            "conversation_id": session.conversation_id,
            "direction": "outgoing" if outgoing else "incoming",
        })
        if not delivered:
            await self.finish(session, "call.ended", skip=recipient)
            return
        if not await self.send(
            peer, {"type": "call.ringing", "conversation_id": session.conversation_id}
        ):
            await self.finish(session, "call.ended", skip=peer)

    async def respond(self, peer: Peer, session: CallSession, signal: CallCommand) -> None:
        if peer is not session.recipient:
            raise HTTPException(403, "Only the recipient may respond")
        if session.accepted:
            raise ConflictError("Call already accepted")
        if signal.type == "call.reject":
            await self.finish(session, "call.rejected")
            return
        await self.require_permission(peer, session)
        session.accepted = True
        await self.notify(session, "call.accepted")

    async def require_permission(self, peer: Peer, session: CallSession) -> None:
        if session.revoked.is_set():
            raise ConflictError("Customer voice permission is required")
        check = call.require_media_activation if session.connected else call.require_signaling_permission
        await run_in_threadpool(check, peer.db, session.conversation_id)
        if session.revoked.is_set():
            raise ConflictError("Customer voice permission is required")

    async def negotiate(
        self, peer: Peer, session: CallSession, signal: SessionDescription | IceCandidate
    ) -> None:
        if peer.account == "operator":
            raise HTTPException(403, "Only the customer may negotiate audio")
        if not session.accepted:
            raise ConflictError("Call must be accepted before negotiation")
        await self.require_permission(peer, session)
        if isinstance(signal, IceCandidate):
            if session.media is None:
                raise ConflictError("Send an audio offer before ICE")
            await session.media.add_ice(signal)
            return
        if session.media is not None:
            raise ConflictError("Audio offer already accepted")

        try:
            from app.voice.peer import AudioPeer
        except ImportError:
            raise ConflictError("Audio transport is unavailable") from None

        media = AudioPeer(settings.ICE_SERVERS, session.transport_changed, revoked=session.revoked)
        session.media = media
        try:
            answer = await media.answer(signal.sdp)
        except ValidationError:
            await media.close()
            session.media = None
            raise
        except Exception as exc:
            logger.warning("Audio negotiation failed (%s)", type(exc).__name__)
            await self.finish(session, "call.failed")
            return
        if monotonic() >= session.deadline:
            await self.finish(session, "call.timeout")
            return
        try:
            await self.require_permission(peer, session)
        except ConflictError:
            await self.finish(session, "call.revoked")
            return
        if not await self.send(peer, {
            "type": "webrtc.answer", "conversation_id": session.conversation_id, "sdp": answer,
        }):
            await self.finish(session, "call.ended", skip=peer)

    async def watch(self, session: CallSession) -> None:
        revoked = asyncio.create_task(session.revoked.wait())
        try:
            while True:
                changed = asyncio.create_task(session.transport_changed.wait())
                try:
                    remaining = None if session.connected else max(0, session.deadline - monotonic())
                    await asyncio.wait(
                        (revoked, changed), timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    changed.cancel()
                    await asyncio.gather(changed, return_exceptions=True)
                async with self.lock:
                    if self.active is not session or session.finalizer is not None:
                        return
                    session.transport_changed.clear()
                    state = session.media.state if session.media is not None else None
                    if session.revoked.is_set():
                        await self.finish(session, "call.revoked")
                        return
                    if state == "failed":
                        await self.finish(session, "call.failed")
                        return
                    if state == "closed":
                        await self.finish(session, "call.ended")
                        return
                    if not session.connected and monotonic() >= session.deadline:
                        await self.finish(session, "call.timeout")
                        return
                    if session.accepted and state == "connected" and not session.connected:
                        await self.activate(session)
        finally:
            revoked.cancel()
            await asyncio.gather(revoked, return_exceptions=True)

    async def activate(self, session: CallSession) -> None:
        if session.activation is None:
            session.activation = asyncio.create_task(self.prepare_voice(session))
            session.activation.add_done_callback(lambda task: self.prepared(session, task))
            return
        if not session.activation.done():
            return
        if session.activation.cancelled():
            await self.finish(session, "call.failed")
            return
        try:
            voice = session.activation.result()
            await run_in_threadpool(self.connect_if_ready, session)
        except VoicePermissionError:
            await self.finish(session, "call.revoked")
            return
        except Exception as exc:
            logger.warning("Could not activate voice (%s)", type(exc).__name__)
            await self.finish(session, "call.failed")
            return
        session.connected = True
        if session.revoked.is_set() or session.media.state != "connected":
            await self.finish(session, "call.failed")
            return
        session.media.voice = voice
        await self.notify(session, "call.connected")

    @staticmethod
    def prepared(session: CallSession, task: asyncio.Task) -> None:
        if not task.cancelled():
            task.exception()
        session.transport_changed.set()

    @staticmethod
    async def prepare_voice(session: CallSession) -> "VoiceMedia":
        from app.voice.live import VoiceMedia

        voice = VoiceMedia(
            session.conversation_id, session.customer_id, session.sessions,
            session.revoked, session.media.playback,
        )
        await voice.prepare(
            build_ai_service(session_factory=session.sessions, authorize=voice.authorize_db)
        )
        return voice

    @staticmethod
    def connect_if_ready(session: CallSession) -> None:
        def ready() -> bool:
            return (
                monotonic() < session.deadline and not session.revoked.is_set()
                and session.media is not None and session.media.state == "connected"
            )

        with session.sessions() as db:
            call.connect_call(db, session.conversation_id, accepted=session.accepted, media_ready=ready)

    async def finish(
        self, session: CallSession, event: str, *, skip: Peer | None = None
    ) -> None:
        if session.finalizer is None:
            if self.active is not session:
                return
            if event == "call.revoked" or session.revoked.is_set():
                event = "call.revoked"
                session.revoked.set()
            elif not session.connected and monotonic() >= session.deadline:
                event = "call.timeout"
            session.finalizer = asyncio.create_task(
                self.finalize(session, event, skip=skip, origin=asyncio.current_task())
            )
            session.finalizer.add_done_callback(self.log_finalizer_error)
            if session.media is not None:
                session.media.stop_media()
        await asyncio.shield(session.finalizer)

    @staticmethod
    def log_finalizer_error(task: asyncio.Task) -> None:
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.error("Call finalization failed (%s)", type(exc).__name__)

    async def finalize(
        self, session: CallSession, event: str, *, skip: Peer | None, origin: asyncio.Task | None
    ) -> None:
        status = "cancelled"
        if event == "call.failed":
            status = "failed"
        elif event == "call.timeout" and not session.accepted:
            status = "missed"
        try:
            if session.activation is not None and not session.activation.done():
                session.activation.cancel()
            if session.watcher is not None and session.watcher is not origin:
                session.watcher.cancel()
            await self.persist_terminal(session, status)
            if session.media is not None:
                try:
                    await session.media.close_transport()
                except Exception as exc:
                    logger.warning("Could not close call transport (%s)", type(exc).__name__)
            session.terminal_event = event
            session.terminal.set()
            await self.notify(session, event, skip=skip)
        finally:
            try:
                try:
                    if session.media is not None:
                        await session.media.close()
                finally:
                    if session.activation is not None:
                        [prepared] = await asyncio.gather(session.activation, return_exceptions=True)
                        if not isinstance(prepared, BaseException) and (
                            session.media is None or session.media.voice is not prepared
                        ):
                            await prepared.close()
            finally:
                session.terminal.set()
                session.subscription.close()
                if self.active is session:
                    self.active = None

    @staticmethod
    async def persist_terminal(session: CallSession, status: str) -> None:
        def persist():
            with session.sessions() as db:
                call.finish_call(db, session.conversation_id, status=status)

        for attempt in range(3):
            try:
                await run_in_threadpool(persist)
                return
            except OperationalError as exc:
                code = getattr(exc.orig, "sqlite_errorcode", 0) & 0xFF
                if attempt == 2 or code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                await asyncio.sleep(0.05 * (attempt + 1))


def get_voice_customer(db: Session, conversation_id: int) -> int:
    target = conversation.get_conversation(db, conversation_id)
    if target.channel != "voice" or target.customer_id is None:
        raise ConflictError("A customer-owned voice conversation is required")
    return target.customer_id


async def serve_signaling(
    websocket: WebSocket, account: Account, db: Session, *, subprotocol: str | None = None
) -> None:
    hub: SignalingHub = websocket.app.state.signaling
    peer = Peer(account, websocket, db)
    try:
        await hub.attach(peer, subprotocol=subprotocol)
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            text = message.get("text")
            if text is None:
                await websocket.close(code=1003)
                return
            if len(text.encode("utf-8")) > MAX_SIGNAL_BYTES:
                await websocket.close(code=1009)
                return
            try:
                signal = signal_adapter.validate_json(text)
                await hub.handle(peer, signal)
            except PayloadError:
                await hub.send(peer, {"type": "error", "detail": "Invalid signaling message"})
            except HTTPException as exc:
                await hub.send(peer, {"type": "error", "detail": exc.detail})
            except ServiceError as exc:
                await hub.send(peer, {"type": "error", "detail": str(exc)})
    except WebSocketDisconnect:
        pass
    finally:
        with CancelScope(shield=True):
            await hub.detach(peer)
