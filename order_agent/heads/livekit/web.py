"""The LiveKit head's web side, served by the existing web app (bot.py's runner app, behind the same login):
the join pass and the call reservation (spec 011, contracts/join-pass.md, data-model.md JoinPass and
CallReservation, research R7/R9).

POST /api/livekit/join validates the call request with the job registry, takes the one shared CALL_SLOT (so a
Pipecat call and a LiveKit call never overlap, FR-008), creates the call's room and the agent's dispatch, and hands
the browser a 60 s join pass for that one room. The reservation keeps the slot until the agent reports the call's
end; if the agent never says the call started (20 s) the slot is freed and the room deleted, and an active call is
checked against the room's participants after 15 minutes, so a crashed agent cannot hold the slot for good.

Plain ASGI callables (no FastAPI/Starlette import, as page_routes.py), and of LiveKit only livekit.api (the web
app must not load the agent framework). The join pass and the LiveKit secret are never logged.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from livekit import api
from loguru import logger

from order_agent.config import Settings
from order_agent.heads.shared.call_request import karachi_now
from order_agent.heads.shared.call_slot import BUSY_TEXT, CALL_SLOT, CallSlot, _read_body
from order_agent.jobs.registry import CallRequest, JobRegistry

AGENT_NAME = "order-agent"  # the agent server's explicit-dispatch name (server.py)
TOKEN_TTL = timedelta(seconds=60)
ROOM_EMPTY_TIMEOUT_SECS = 30
ROOM_MAX_PARTICIPANTS = 2  # the caller and the agent
RESERVE_SECS = 20.0  # the page's "agent did not join" wait
CAP_SECS = 15 * 60.0
RECHECK_SECS = 60.0
UNAVAILABLE_TEXT = "The call service is unavailable right now. Please try again later."
TOO_LARGE_TEXT = "Request too large."


@dataclass(frozen=True)
class JoinPass:
    """What the browser gets: the LiveKit URL, a token for one room, the room and the call id."""

    url: str
    token: str
    room: str
    call_id: str


@dataclass
class CallReservation:
    """The call holding CALL_SLOT: reserved when its pass is issued, active once the agent reports call-start."""

    call_id: str
    room: str
    job_id: str
    state: Literal["reserved", "active"]
    reserved_at: datetime
    started_at: datetime | None = None


def livekit_api(settings: Settings) -> Any:
    return api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret)


def join_token(settings: Settings, call_id: str, room: str) -> str:
    grants = api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True, can_publish_data=False)
    return (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(f"caller-{call_id}")
        .with_name("Caller")
        .with_grants(grants)
        .with_ttl(TOKEN_TTL)
        .to_jwt()
    )


class Refused(Exception):
    def __init__(self, status: int, error: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.body = {"error": error, "message": message}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class LiveKitCalls:
    """The join pass and the one reservation. Event-loop code only, like CallSlot."""

    def __init__(
        self,
        settings: Callable[[], Settings],
        registry: JobRegistry,
        *,
        slot: CallSlot = CALL_SLOT,
        api_factory: Callable[[Settings], Any] = livekit_api,
        clock: Callable[[], datetime] = karachi_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._settings = settings
        self.registry = registry
        self.slot = slot
        self._api_factory = api_factory
        self._clock = clock  # Karachi time, for the job's own checks (a deliver-by too soon)
        self._sleep = sleep
        self._now = now
        self.reservation: CallReservation | None = None
        self._timer: asyncio.Task | None = None

    def settings(self) -> Settings:
        return self._settings()

    # --- the join pass

    async def join(self, raw: bytes) -> JoinPass:
        """A join pass for a new call, or Refused (409 busy, 400 bad request, 503 unavailable)."""
        if self.slot.busy:
            raise Refused(409, "busy", BUSY_TEXT)
        request = self._parse(raw)
        settings = self.settings()
        if not settings.livekit_configured:
            logger.error("LiveKit is not configured (LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET)")
            raise Refused(503, "unavailable", UNAVAILABLE_TEXT)
        if not self.slot.try_acquire():
            raise Refused(409, "busy", BUSY_TEXT)
        call_id = str(uuid.uuid4())
        room = f"call-{call_id}"
        reservation = CallReservation(call_id, room, request.job_id, "reserved", self._now())
        self.reservation = reservation
        try:
            token = join_token(settings, call_id, room)
            await self._open_call(settings, request, call_id, room)
        except Exception as exc:
            logger.error(f"LiveKit call {call_id} not set up ({type(exc).__name__}); slot released")
            self._clear(reservation)
            await self._delete_room(room)
            raise Refused(503, "unavailable", UNAVAILABLE_TEXT) from None
        logger.info(f"LiveKit call {call_id} reserved ({request.job_id})")
        self._start_timer(self._expire(reservation))
        return JoinPass(url=settings.livekit_url, token=token, room=room, call_id=call_id)

    def _parse(self, raw: bytes) -> CallRequest:
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            raise Refused(400, "bad_request", "The call request is not valid JSON.") from None
        try:
            return self.registry.parse_request(body, self._clock())
        except ValueError as exc:
            logger.warning(f"Join request refused: {exc}")
            raise Refused(400, "bad_request", str(exc)) from None

    async def _open_call(self, settings: Settings, request: CallRequest, call_id: str, room: str) -> None:
        metadata = {"call_id": call_id, "job_id": request.job_id, "choice_id": request.choice_id,
                    "fields": request.fields}
        lk = self._api_factory(settings)
        try:
            await lk.room.create_room(api.CreateRoomRequest(
                name=room, empty_timeout=ROOM_EMPTY_TIMEOUT_SECS, max_participants=ROOM_MAX_PARTICIPANTS))
            await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(
                agent_name=AGENT_NAME, room=room, metadata=json.dumps(metadata)))
        finally:
            await lk.aclose()

    # --- the agent's call-start and call-end

    def call_started(self, call_id: str, room: str, job_id: str) -> bool:
        """True when this is the reserved call (it becomes active); False for any other, expired or reused call."""
        current = self.reservation
        if (current is None or current.state != "reserved" or current.call_id != call_id or current.room != room
                or current.job_id != job_id):
            logger.warning("Call start refused: not the reserved call")
            return False
        current.state = "active"
        current.started_at = self._now()
        logger.info(f"LiveKit call {call_id} started")
        self._start_timer(self._cap(current))
        return True

    def call_ended(self, call_id: str, room: str) -> bool:
        """Frees the slot when this is the current call; an unknown or already-ended call is ignored."""
        current = self.reservation
        if current is None or current.call_id != call_id or current.room != room:
            return False
        logger.info(f"LiveKit call {call_id} ended")
        self._clear(current)
        return True

    # --- safety nets

    def _start_timer(self, coro) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = asyncio.ensure_future(coro)

    async def _expire(self, reservation: CallReservation) -> None:
        await self._sleep(RESERVE_SECS)
        if self.reservation is reservation and reservation.state == "reserved":
            logger.warning(f"LiveKit call {reservation.call_id}: the agent did not start it in time; slot released")
            self._timer = None  # this task: _clear must not cancel it before the room is deleted
            self._clear(reservation)
            await self._delete_room(reservation.room)

    async def _cap(self, reservation: CallReservation) -> None:
        await self._sleep(CAP_SECS)
        while self.reservation is reservation:
            if await self._room_empty(reservation.room):
                logger.warning(f"LiveKit call {reservation.call_id}: no call-end and no caller in the room; slot released")
                self._timer = None
                self._clear(reservation)
                return
            await self._sleep(RECHECK_SECS)

    async def _room_empty(self, room: str) -> bool:
        """True when the room is gone or has no caller in it (an agent left alone is no call); False while in use or
        when LiveKit cannot be asked."""
        try:
            lk = self._api_factory(self.settings())
        except Exception as exc:
            logger.warning(f"LiveKit not asked about room ({type(exc).__name__})")
            return False
        try:
            found = await lk.room.list_participants(api.ListParticipantsRequest(room=room))
            return not any(p.kind != api.ParticipantInfo.Kind.AGENT for p in found.participants)
        except api.ServerError as exc:
            if exc.code == api.ServerErrorCode.NOT_FOUND:
                return True
            logger.warning(f"LiveKit room check failed ({exc.code})")
            return False
        except Exception as exc:
            logger.warning(f"LiveKit room check failed ({type(exc).__name__})")
            return False
        finally:
            await lk.aclose()

    def _clear(self, reservation: CallReservation) -> None:
        if self.reservation is not reservation:
            return
        self.reservation = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.slot.release()

    async def _delete_room(self, room: str) -> None:
        try:
            lk = self._api_factory(self.settings())
        except Exception as exc:
            logger.warning(f"Room not deleted ({type(exc).__name__})")
            return
        try:
            await lk.room.delete_room(api.DeleteRoomRequest(room=room))
        except Exception as exc:
            logger.warning(f"Room not deleted ({type(exc).__name__})")
        finally:
            await lk.aclose()


# --- ASGI plumbing


async def _respond(scope, send, status: int, content_type: str, body: bytes, cache: bytes = b"no-store",
                   extra: list | None = None) -> None:
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", content_type.encode("ascii")),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", cache),
            (b"x-content-type-options", b"nosniff"),
            *(extra or []),
        ],
    })
    await send({"type": "http.response.body", "body": b"" if scope.get("method") == "HEAD" else body})


async def _respond_json(scope, send, status: int, data: Any, cache: bytes = b"no-store") -> None:
    await _respond(scope, send, status, "application/json", json.dumps(data).encode("utf-8"), cache)


class JoinApi:
    """POST /api/livekit/join -> 200 JoinPass, or 400/409/413/503 {"error", "message"} (contracts/join-pass.md)."""

    def __init__(self, calls: LiveKitCalls) -> None:
        self.calls = calls

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("method") != "POST":
            await _respond(scope, send, 405, "text/plain; charset=utf-8", b"Method not allowed",
                           extra=[(b"allow", b"POST")])
            return
        if self.calls.slot.busy:  # before reading the body, as the Pipecat /start guard
            await _respond_json(scope, send, 409, {"error": "busy", "message": BUSY_TEXT})
            return
        raw = await _read_body(receive)
        if raw is None:
            await _respond_json(scope, send, 413, {"error": "bad_request", "message": TOO_LARGE_TEXT})
            return
        try:
            join_pass = await self.calls.join(raw)
        except Refused as refused:
            await _respond_json(scope, send, refused.status, refused.body)
            return
        await _respond_json(scope, send, 200, asdict(join_pass))
