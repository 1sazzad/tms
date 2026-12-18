from collections.abc import Callable
from hashlib import sha256
from ipaddress import IPv6Address, ip_address
from re import fullmatch
from typing import Annotated

from fastapi import Depends, HTTPException, Path
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection

from app.ai.orchestrator import AIOrchestrator
from app.ai.providers.gemini import GeminiProvider
from app.ai.providers.ollama import OllamaProvider
from app.core.config import Account, settings
from app.db.session import get_db
from app.repositories import conversation as conversation_repo
from app.schemas.base import SQLITE_MAX_ID
from app.services.ai import AIService


def build_ai_service(
    *,
    session_factory: Callable[[], Session] | None = None,
    authorize: Callable[[Session, int], None] | None = None,
) -> AIService:
    orchestrator = AIOrchestrator(
        settings, gemini=GeminiProvider(settings), ollama=OllamaProvider(settings)
    )
    if session_factory is None:
        return AIService(orchestrator, authorize=authorize)
    return AIService(orchestrator, session_factory=session_factory, authorize=authorize)


async def get_ai_service() -> AIService:
    return build_ai_service()


DatabaseSession = Annotated[Session, Depends(get_db)]
PositivePathID = Annotated[int, Path(gt=0, le=SQLITE_MAX_ID)]
ChatAIService = Annotated[AIService, Depends(get_ai_service)]


def is_loopback(connection: HTTPConnection) -> bool:
    if connection.client is None:
        return False
    try:
        address = ip_address(connection.client.host)
    except ValueError:
        return False
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


def get_account(connection: HTTPConnection) -> Account:
    if not is_loopback(connection):
        raise HTTPException(403, "Forbidden")
    values = connection.headers.getlist("authorization")
    if len(values) == 1:
        scheme, _, token = values[0].partition(" ")
        if scheme.lower() == "bearer" and fullmatch(r"[0-9a-f]{64}", token):
            account = settings.AUTH_TOKEN_DIGESTS.get(sha256(token.encode("ascii")).hexdigest())
            if account is not None:
                return account
    raise HTTPException(401, "Authentication required", headers={"WWW-Authenticate": "Bearer"})


CurrentAccount = Annotated[Account, Depends(get_account)]


def require_operator(account: CurrentAccount) -> None:
    if account != "operator":
        raise HTTPException(403, "Forbidden")


def require_customer_access(account: Account, customer_id: int | None) -> None:
    if account != "operator" and account != customer_id:
        raise HTTPException(404, "Customer not found")


def check_conversation_access(db: Session, account: Account, conversation_id: int) -> None:
    if account == "operator":
        return
    # End the read transaction before a service starts its own transaction.
    with db.begin():
        conversation = conversation_repo.get_conversation(db, conversation_id)
        if conversation is None or conversation.customer_id != account:
            raise HTTPException(404, "Conversation not found")


def require_conversation_access(
    account: CurrentAccount, conversation_id: PositivePathID, db: DatabaseSession
) -> int:
    check_conversation_access(db, account, conversation_id)
    return conversation_id


OwnedConversationID = Annotated[int, Depends(require_conversation_access)]
