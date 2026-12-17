from typing import Annotated

from fastapi import Depends, Path
from sqlalchemy.orm import Session

from app.ai.orchestrator import AIOrchestrator
from app.ai.providers.gemini import GeminiProvider
from app.ai.providers.ollama import OllamaProvider
from app.core.config import settings
from app.db.session import get_db
from app.schemas.base import SQLITE_MAX_ID
from app.services.ai import AIService


async def get_ai_service() -> AIService:
    orchestrator = AIOrchestrator(
        settings, gemini=GeminiProvider(settings), ollama=OllamaProvider(settings)
    )
    return AIService(orchestrator)


DatabaseSession = Annotated[Session, Depends(get_db)]
PositivePathID = Annotated[int, Path(gt=0, le=SQLITE_MAX_ID)]
ChatAIService = Annotated[AIService, Depends(get_ai_service)]
