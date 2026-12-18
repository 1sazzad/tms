import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, status
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import (
    CurrentAccount,
    DatabaseSession,
    OwnedConversationID,
    PositivePathID,
    check_conversation_access,
    require_operator,
)
from app.api.signaling import CallSession, SignalingHub, serve_signaling
from app.schemas.base import SQLITE_MAX_ID
from app.schemas.call import CallCreate, CallResponse, CallStatusUpdate
from app.services import call, conversation
from app.services.exceptions import ConflictError, NotFoundError
from app.services.voice_access import watch_revocation


router = APIRouter(prefix="/calls", tags=["Calls"])
ws_router = APIRouter()


@router.post("", response_model=CallResponse, status_code=status.HTTP_201_CREATED)
def create_call(payload: CallCreate, account: CurrentAccount, db: DatabaseSession):
    if payload.direction == "outgoing":
        require_operator(account)
    check_conversation_access(db, account, payload.conversation_id)
    return call.create_call(db, **payload.model_dump())


@router.get("/{conversation_id}", response_model=CallResponse)
def get_call(conversation_id: OwnedConversationID, db: DatabaseSession):
    return call.get_call(db, conversation_id)


@router.patch(
    "/{conversation_id}/status",
    response_model=CallResponse,
    dependencies=[Depends(require_operator)],
)
async def update_call_status(
    request: Request,
    conversation_id: PositivePathID,
    payload: CallStatusUpdate,
    db: DatabaseSession,
):
    hub: SignalingHub = request.app.state.signaling
    async with hub.lock:
        if hub.active is not None and hub.active.conversation_id == conversation_id:
            raise HTTPException(409, "Call is managed by signaling")
        return await run_in_threadpool(
            call.update_call_status, db, conversation_id, status=payload.status
        )


def get_socket_call(
    account: CurrentAccount,
    conversation_id: int,
    db: DatabaseSession,
) -> tuple[CallResponse, int | None]:
    check_conversation_access(db, account, conversation_id)
    try:
        snapshot = CallResponse.model_validate(call.get_call(db, conversation_id))
        customer_id = conversation.get_conversation(db, conversation_id).customer_id
        return snapshot, customer_id
    except NotFoundError:
        raise HTTPException(404, "Call not found") from None


@ws_router.websocket("/ws/v1")
async def call_socket(
    websocket: WebSocket,
    account: CurrentAccount,
    db: DatabaseSession,
    conversation_id: Annotated[int | None, Query(gt=0, le=SQLITE_MAX_ID)] = None,
):
    if conversation_id is None:
        await serve_signaling(websocket, account, db)
        return
    snapshot, customer_id = await run_in_threadpool(get_socket_call, account, conversation_id, db)
    if snapshot.status != "connected":
        await websocket.accept()
        await websocket.send_json(snapshot.model_dump(mode="json"))
        await websocket.close()
        return

    if customer_id is None:
        raise HTTPException(409, "Customer voice permission is required")

    active = websocket.app.state.signaling.active
    if active is not None and active.conversation_id != conversation_id:
        active = None
    with watch_revocation(customer_id) as revoked:
        try:
            await run_in_threadpool(call.require_media_activation, db, snapshot.conversation_id)
        except NotFoundError:
            raise HTTPException(404, "Call not found") from None
        except ConflictError as exc:
            raise HTTPException(409, str(exc)) from None
        if revoked.is_set():
            raise HTTPException(409, "Customer voice permission is required")

        await websocket.accept()
        await websocket.send_json(snapshot.model_dump(mode="json"))
        await wait_for_call_end(websocket, revoked, active)


async def wait_for_call_end(
    websocket: WebSocket, revoked: asyncio.Event, active: CallSession | None
) -> None:
    received = asyncio.create_task(websocket.receive())
    ended = revoked if active is None else active.terminal
    tasks = [received, asyncio.create_task(ended.wait())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if received.done() and received.result()["type"] == "websocket.disconnect":
            return
        if not ended.is_set():
            await websocket.close(code=1003)
            return
        event = "call.revoked" if active is None else active.terminal_event
        if event is not None:
            await websocket.send_json({"type": event})
        await websocket.close(code=1008 if event == "call.revoked" else 1000)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
