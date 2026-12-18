from typing import Annotated, Literal

from pydantic import Field, StrictInt, StringConstraints, TypeAdapter, model_validator

from app.schemas.base import PositiveID, RequestSchema


MAX_SIGNAL_BYTES = 64 * 1024
MAX_ICE_CANDIDATES = 64


class CallCommand(RequestSchema):
    type: Literal["call.start", "call.invite", "call.accept", "call.reject", "call.end"]
    conversation_id: PositiveID


class SessionDescription(RequestSchema):
    type: Literal["webrtc.offer"]
    conversation_id: PositiveID
    sdp: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=48 * 1024)]


class IceCandidate(RequestSchema):
    type: Literal["webrtc.ice_candidate"]
    conversation_id: PositiveID
    candidate: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=2048)] | None
    sdpMid: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=256)] | None = None
    sdpMLineIndex: Annotated[StrictInt, Field(ge=0, le=65535)] | None = None

    @model_validator(mode="after")
    def check_media_section(self):
        if self.candidate is not None and self.sdpMid is None and self.sdpMLineIndex is None:
            raise ValueError("ICE candidate requires a media section")
        return self


Signal = Annotated[CallCommand | SessionDescription | IceCandidate, Field(discriminator="type")]
signal_adapter = TypeAdapter(Signal)
