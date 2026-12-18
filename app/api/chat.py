from fastapi import APIRouter, Request, status
from fastapi.routing import APIRoute

from app.api.dependencies import ChatAIService, OwnedConversationID
from app.api.exception_handlers import handle_chat_error
from app.schemas.chat import ChatError, ChatRequest, ChatResponse
from app.schemas.message import MessageCreateBody


class ChatRoute(APIRoute):
    def get_route_handler(self):
        route_handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await route_handler(request)
            except Exception as exc:
                return await handle_chat_error(request, exc)

        return handle


router = APIRouter(prefix="/conversations", tags=["Conversations"], route_class=ChatRoute)


@router.post(
    "/{conversation_id}/chat",
    response_model=ChatResponse,
    status_code=status.HTTP_201_CREATED,
    responses={code: {"model": ChatError} for code in (401, 403, 404, 409, 422, 500, 502, 503, 504)},
    description=(
        "The user message can remain saved after an inference failure or cancellation. "
        "Client disconnect does not guarantee cancellation, and an in-flight database "
        "write can finish after cancellation. Repeating a request can create another turn."
    ),
)
async def chat(
    conversation_id: OwnedConversationID,
    payload: ChatRequest,
    service: ChatAIService,
) -> ChatResponse:
    result = await service.generate_reply(
        conversation_id, MessageCreateBody(role="user", content=payload.content)
    )
    return ChatResponse(
        conversation_id=conversation_id,
        user_message_id=result.user_message_id,
        assistant_message_id=result.assistant_message_id,
        content=result.response.content,
    )
