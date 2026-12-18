import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Literal

from sqlalchemy.orm import Session

from app.ai.orchestrator import AIOrchestrator
from app.ai.types import LLMMessage, LLMRequest, LLMResponse
from app.core.config import Settings, settings
from app.db.session import SessionLocal
from app.repositories.message import HistoryMessage
from app.schemas.base import SQLITE_MAX_ID
from app.schemas.message import MessageCreateBody
from app.services import knowledge_retrieval, message, policy_answer
from app.services.exceptions import ConflictError, ValidationError
from app.services.policy_answer import Language, PolicyAnswer

_SYSTEM_INSTRUCTIONS = (
    "You are the TMS conversation assistant. Reply with a brief friendly greeting in "
    "Bangla or English to match the greeting you received. Do not include business facts, "
    "policies, prices, availability, or claims that any business action was completed."
)
_UNRECOGNIZED = {
    "en": "Please ask a specific question about returns, delivery fees, or support hours.",
    "bn": "অনুগ্রহ করে পণ্য ফেরত, ডেলিভারি চার্জ বা সাপোর্টের সময় নিয়ে একটি নির্দিষ্ট প্রশ্ন করুন।",
}
_turn_slot = Lock()


@dataclass(frozen=True, slots=True)
class AITurnResult:
    user_message_id: int
    assistant_message_id: int
    response: LLMResponse
    execution: Literal["deterministic", "inference"]
    policy: PolicyAnswer
    retrieved_sources: tuple[tuple[int, int], ...]


class AIService:
    def __init__(
        self,
        orchestrator: AIOrchestrator,
        *,
        session_factory: Callable[[], Session] = SessionLocal,
        config: Settings = settings,
        authorize: Callable[[Session, int], None] | None = None,
    ) -> None:
        self._orchestrator = orchestrator
        self._session_factory = session_factory
        self._history_byte_limit = config.AI_MAX_CONTEXT_TOKENS
        self._authorize = authorize

    async def generate_reply(
        self, conversation_id: int, user_message: MessageCreateBody,
        *, language_hint: Language | None = None,
    ) -> AITurnResult:
        if type(conversation_id) is not int or not 1 <= conversation_id <= SQLITE_MAX_ID:
            raise ValidationError("Invalid conversation ID")
        if user_message.role != "user":
            raise ValidationError("AI turns require a user message")
        if not _turn_slot.acquire(blocking=False):
            raise ConflictError("An AI turn is already active")

        loop = asyncio.get_running_loop()
        worker = None
        try:
            worker = loop.run_in_executor(
                None, self._prepare_turn, conversation_id, user_message.content, language_hint
            )
            user_message_id, history, routing, sources = await asyncio.shield(worker)
            if routing.route == "greeting":
                if self._authorize is not None:
                    await asyncio.to_thread(self._check_authorization, conversation_id)
                response = await self._orchestrator.generate(_greeting_request(routing.language))
                worker = loop.run_in_executor(
                    None, self._persist_reply, conversation_id, history, response.content
                )
                assistant_message_id = await asyncio.shield(worker)
                execution = "inference"
            else:
                worker = loop.run_in_executor(
                    None, self._persist_policy_reply, conversation_id, history, routing
                )
                assistant_message_id, response, routing = await asyncio.shield(worker)
                execution = "deterministic"
            return AITurnResult(user_message_id, assistant_message_id, response, execution, routing, sources)
        finally:
            if worker is not None and not worker.done():
                # Cancellation of the caller cannot stop a running database worker.
                worker.add_done_callback(_release_after_worker)
            else:
                _turn_slot.release()

    def _prepare_turn(
        self, conversation_id: int, content: str, language_hint: Language | None
    ) -> tuple[int, tuple[HistoryMessage, ...], PolicyAnswer, tuple[tuple[int, int], ...]]:
        with self._session_factory() as db:
            user_message_id = message.create_ai_user_message(
                db, conversation_id=conversation_id, content=content, authorize=self._authorize
            )
        with self._session_factory() as db:
            history = message.get_turn_history(
                db,
                conversation_id=conversation_id,
                user_message_id=user_message_id,
                byte_limit=self._history_byte_limit,
            )
        current = history[-1].content
        routing = policy_answer.classify_policy_question(current, language_hint=language_hint)
        with self._session_factory() as db:
            try:
                matches = knowledge_retrieval.search_knowledge(db, current)
            except ValidationError:
                # The audit query limits do not limit deterministic routing.
                matches = []
        sources = tuple((match.document_id, match.chunk_id) for match in matches)
        return user_message_id, history, routing, sources

    def _check_authorization(self, conversation_id: int) -> None:
        if self._authorize is not None:
            with self._session_factory() as db, db.begin():
                self._authorize(db, conversation_id)

    def _persist_policy_reply(
        self, conversation_id: int, history: tuple[HistoryMessage, ...], routing: PolicyAnswer
    ) -> tuple[int, LLMResponse, PolicyAnswer]:
        resolved = routing
        content = ""

        def answer(db: Session) -> str:
            nonlocal resolved, content
            # Resolve after the assistant-write transaction owns SQLite's write lock.
            resolved = policy_answer.resolve_policy_answer(db, routing)
            content = resolved.answer or _UNRECOGNIZED[resolved.language]
            return content

        assistant_id = self._persist_reply(conversation_id, history, answer)
        return assistant_id, LLMResponse(content), resolved

    def _persist_reply(
        self, conversation_id: int, history: tuple[HistoryMessage, ...],
        content: str | Callable[[Session], str],
    ) -> int:
        with self._session_factory() as db:
            return message.create_assistant_reply(
                db,
                conversation_id=conversation_id,
                content=content,
                expected_history=history,
                byte_limit=self._history_byte_limit,
                authorize=self._authorize,
            )


def _release_after_worker(worker: asyncio.Future) -> None:
    try:
        if not worker.cancelled():
            worker.exception()
    finally:
        _turn_slot.release()


def _greeting_request(language: Language) -> LLMRequest:
    # Never forward conversation history, raw input, or retrieved document text.
    return LLMRequest((
        LLMMessage("system", _SYSTEM_INSTRUCTIONS),
        LLMMessage("user", "হ্যালো!" if language == "bn" else "Hello!"),
    ))
