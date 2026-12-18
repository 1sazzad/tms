import asyncio
import logging
from ipaddress import IPv6Address, ip_address
from re import IGNORECASE, fullmatch
from typing import TYPE_CHECKING

from aiortc import (
    RTCConfiguration, RTCIceCandidate, RTCIceServer, RTCPeerConnection, RTCSessionDescription,
)
from aiortc.exceptions import InternalError, InvalidAccessError, InvalidStateError, OperationError
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from aiortc.sdp import MediaDescription, SessionDescription, candidate_from_sdp

from app.core.config import IceServerSettings, settings
from app.schemas.signaling import MAX_ICE_CANDIDATES, IceCandidate
from app.services.exceptions import ConflictError, ValidationError
from app.voice.media import InboundAudio, OutboundAudioTrack

if TYPE_CHECKING:
    from app.voice.live import VoiceMedia


NEGOTIATION_TIMEOUT_SECONDS = 8
ICE_TIMEOUT_SECONDS = 3

# aiortc's debug logs include full SDP with ICE credentials.
logging.getLogger("aiortc.rtcpeerconnection").setLevel(logging.INFO)


def _candidate_allowed(candidate: RTCIceCandidate) -> bool:
    if (
        candidate.component != 1
        or candidate.protocol.lower() not in {"udp", "tcp"}
        or candidate.type not in {"host", "srflx", "prflx", "relay"}
        or not 1 <= candidate.port <= 65535
        or not 0 <= candidate.priority <= 2**32 - 1
    ):
        raise ValidationError("Invalid ICE candidate")
    try:
        address = ip_address(candidate.ip)
    except ValueError:
        if not fullmatch(r"[a-z0-9-]{1,63}\.local", candidate.ip, flags=IGNORECASE):
            raise ValidationError("Invalid ICE candidate address") from None
        return settings.WEBRTC_ALLOW_PRIVATE_ICE
    if isinstance(address, IPv6Address):
        if (
            address.sixtofour is not None or address.teredo is not None
            or address.is_site_local or address.scope_id is not None
        ):
            return False
        address = address.ipv4_mapped or address
    if address.is_multicast or address.is_unspecified:
        raise ValidationError("Invalid ICE candidate address")
    if address.is_link_local or (address.is_reserved and not address.is_loopback):
        return False
    return settings.WEBRTC_ALLOW_PRIVATE_ICE or address.is_global


def _audio_offer(sdp: str) -> MediaDescription:
    try:
        description = SessionDescription.parse(sdp)
    except (AssertionError, AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise ValidationError("Invalid SDP offer") from None
    if len(description.media) != 1:
        raise ValidationError("Offer must contain one audio section")
    media = description.media[0]
    if (
        media.kind != "audio"
        or not 1 <= media.port <= 65535
        or media.profile != "UDP/TLS/RTP/SAVPF"
        or not media.rtcp_mux
        or media.direction not in {"sendrecv", "sendonly"}
        or not media.rtp.muxId
        or media.dtls is None
        or not media.dtls.fingerprints
    ):
        raise ValidationError("Offer must contain one encrypted sending audio section")
    if len(media.ice_candidates) > MAX_ICE_CANDIDATES:
        raise ValidationError("ICE candidate limit reached")
    for candidate in media.ice_candidates:
        if not _candidate_allowed(candidate):
            raise ValidationError("Offer contains a disallowed ICE address")
    return media


class AudioPeer:
    def __init__(
        self, servers: list[IceServerSettings], changed: asyncio.Event, *,
        revoked: asyncio.Event | None = None,
    ):
        configuration = RTCConfiguration(iceServers=[
            RTCIceServer(
                urls=server.urls,
                username=server.username,
                credential=server.credential.get_secret_value() if server.credential else None,
            )
            for server in servers
        ])
        self._connection = RTCPeerConnection(configuration)
        self._changed = changed
        self._capture_failed = False
        self.playback = OutboundAudioTrack(revoked=revoked)
        self._inbound: InboundAudio | None = None
        self._capture_task: asyncio.Task[None] | None = None
        self.voice: "VoiceMedia | None" = None
        self._connection.on("track", self._start_capture)
        self._connection.on("connectionstatechange", changed.set)
        self._close_task: asyncio.Task[None] | None = None
        self._shutdown_task: asyncio.Task[None] | None = None
        self._media_stopped = False
        self._mid: str | None = None
        self._ice_count = 0
        self._ice_complete = False

    @property
    def state(self) -> str:
        state = self._connection.connectionState
        return "failed" if self._capture_failed and state != "closed" else state

    async def answer(self, sdp: str) -> str:
        media = _audio_offer(sdp)
        self._connection.addTransceiver(self.playback, direction="sendrecv")
        try:
            async with asyncio.timeout(NEGOTIATION_TIMEOUT_SECONDS):
                await self._connection.setRemoteDescription(RTCSessionDescription(sdp, "offer"))
                answer = await self._connection.createAnswer()
                await self._connection.setLocalDescription(answer)
        except (AssertionError, AttributeError, IndexError, TypeError, ValueError, InvalidAccessError):
            raise ValidationError("Invalid SDP offer") from None
        except (InternalError, InvalidStateError, OperationError, OSError, TimeoutError):
            raise ConflictError("Audio negotiation failed") from None

        self._mid = media.rtp.muxId
        self._ice_count = len(media.ice_candidates)
        self._ice_complete = media.ice_candidates_complete
        return self._connection.localDescription.sdp

    def _start_capture(self, track: MediaStreamTrack) -> None:
        if track.kind != "audio" or self._inbound is not None:
            track.stop()
            return
        self._inbound = InboundAudio(track)
        self._capture_task = asyncio.create_task(self._read_capture(self._inbound))

    async def _read_capture(self, inbound: InboundAudio) -> None:
        try:
            while True:
                chunk = await inbound.recv()
                if self.voice is not None:
                    await self.voice.capture(chunk)
        except MediaStreamError:
            pass
        except Exception as exc:
            logging.getLogger(__name__).warning("Inbound audio failed (%s)", type(exc).__name__)
            self._capture_failed = True
            self._changed.set()
        finally:
            inbound.stop()

    async def add_ice(self, signal: IceCandidate) -> None:
        if self._mid is None:
            raise ConflictError("Send an audio offer before ICE")
        if signal.sdpMid not in (None, self._mid) or signal.sdpMLineIndex not in (None, 0):
            raise ValidationError("ICE candidate must target the audio section")
        if self._ice_complete:
            if signal.candidate is None:
                return
            raise ConflictError("ICE gathering already ended")

        candidate = None
        if signal.candidate is not None:
            if self._ice_count >= MAX_ICE_CANDIDATES:
                raise ConflictError("ICE candidate limit reached")
            value = signal.candidate.removeprefix("candidate:")
            if value == signal.candidate:
                raise ValidationError("Invalid ICE candidate")
            try:
                candidate = candidate_from_sdp(value)
            except (AssertionError, ValueError):
                raise ValidationError("Invalid ICE candidate") from None
            if not _candidate_allowed(candidate):
                self._ice_count += 1
                return
            candidate.sdpMid = self._mid
            candidate.sdpMLineIndex = 0

        try:
            async with asyncio.timeout(ICE_TIMEOUT_SECONDS):
                await self._connection.addIceCandidate(candidate)
        except (InvalidStateError, ValueError, OSError, TimeoutError):
            raise ConflictError("ICE candidate could not be added") from None
        if candidate is None:
            self._ice_complete = True
        else:
            self._ice_count += 1

    async def close(self) -> None:
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._shutdown_task)

    async def _shutdown(self) -> None:
        try:
            await self.close_transport()
        finally:
            if self.voice is not None:
                await self.voice.close()

    def stop_media(self) -> None:
        if self._media_stopped:
            return
        self._media_stopped = True
        if self.voice is not None:
            self.voice.stop()
        self.playback.stop()

    async def close_transport(self) -> None:
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        self.stop_media()
        try:
            if self._inbound is not None:
                self._inbound.stop()
            if self._capture_task is not None:
                self._capture_task.cancel()
                await asyncio.gather(self._capture_task, return_exceptions=True)
                self._capture_task = None
            self._inbound = None
        finally:
            await self._connection.close()
