"""The LiveKit head's web side, served by the existing web app (bot.py's runner app, behind the same login):
the join pass and the call reservation (spec 011, contracts/join-pass.md, data-model.md JoinPass and
CallReservation, research R7/R9).

POST /api/livekit/join validates the call request with the job registry, takes the one shared CALL_SLOT (so a
Pipecat call and a LiveKit call never overlap, FR-008), creates the call's room and the agent's dispatch, and hands
the browser a 60 s join pass for that one room. The reservation keeps the slot until the agent reports the call's
end; if the agent never says the call started (20 s) the slot is freed and the room deleted, and an active call's
room is checked every minute from a minute after it started: two answers in a row with no room, no agent or no
caller end it (one could be a page reconnecting), so a crashed agent cannot hold the slot; and every call ends 30
minutes after it started, whatever LiveKit says. Ending it deletes the room first (the agent's session closes and
posts call-end), then frees the slot.

Phone calls (spec 012) share all of it: POST /api/livekit/phone-call takes the same slot and dispatches the agent with
the id of a saved phone; the page gets a hidden, listen-only pass, and the agent posts each step of the dialling to
/internal/livekit/phone-status. This module is the only writer of the call's record. A phone call has no caller in
the room while it rings or waits for its next attempt, and it goes on when the page is closed.

Plain ASGI callables (no FastAPI/Starlette import, as page_routes.py), and of LiveKit only livekit.api (the web
app must not load the agent framework). The join pass and the LiveKit secret are never logged.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from livekit import api
from loguru import logger

from order_agent.config import Settings, load_settings
from order_agent.heads.livekit.phone.phones import PhonesError, SavedPhone, find_phone, load_phones
from order_agent.heads.livekit.phone.records import PhoneRecord, PhoneRecords
from order_agent.heads.livekit.phone.results import ANSWERED, ATTEMPT_RESULTS, CANCELLED, FAULT
from order_agent.heads.shared.call_request import karachi_now
from order_agent.heads.shared.call_slot import BUSY_TEXT, CALL_SLOT, CallSlot, read_body
from order_agent.jobs.registry import RESTAURANT_ORDER, CallRequest, JobRegistry

TOKEN_TTL = timedelta(seconds=60)
ROOM_EMPTY_TIMEOUT_SECS = 30
ROOM_MAX_PARTICIPANTS = 2  # the caller and the agent
PHONE_ROOM_MAX_PARTICIPANTS = 5  # the agent, the page (twice while it reconnects), the phone and one it replaces
ROOM_DELETE_SECS = 5.0  # LiveKit not answering never holds the slot longer than this
PHONE_ROOM_SPARE_SECS = 60  # on top of the longest time a phone call can have only the agent in its room
WATCHER_PREFIX = "watcher-"  # the page's identity on a phone call
JOB_PHONES = {RESTAURANT_ORDER: "restaurant"}  # the jobs that phone somebody, and the purpose of the phones they call
PHONE_STEPS = ("dialling", "ringing", ANSWERED, "waiting_retry", "finished")  # the agent's status posts
RESERVE_SECS = 20.0  # the page's "agent did not join" wait
FIRST_CHECK_SECS = 60.0  # the room's first liveness check, after call-start
RECHECK_SECS = 60.0
EMPTY_CHECKS = 2  # empty answers in a row that end the call (one may be a brief reconnect)
CEILING_SECS = 30 * 60.0  # every call is ended this long after call-start
PICK_PHONE_TEXT = "Pick one of the saved phones."
UNAVAILABLE_TEXT = "The call service is unavailable right now. Please try again later."
TOO_LARGE_TEXT = "Request too large."
JSON_ONLY_TEXT = b"Content-Type must be application/json"


@dataclass(frozen=True)
class JoinPass:
    """What the browser gets: the LiveKit URL, a token for one room, the room and the call id."""

    url: str
    token: str
    room: str
    call_id: str


@dataclass
class CallReservation:
    """The call holding CALL_SLOT: reserved when its pass is issued, active once the agent reports call-start, ending
    while a phone call's room is being deleted. ``record``: a phone call's."""

    call_id: str
    room: str
    job_id: str
    state: Literal["reserved", "active", "ending"]
    reserved_at: datetime
    started_at: datetime | None = None
    record: PhoneRecord | None = None
    ended: asyncio.Event = field(default_factory=asyncio.Event)  # a phone call's room is gone and the slot free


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


def watcher_token(settings: Settings, call_id: str, room: str) -> str:
    """The page's pass on a phone call: hidden and listen-only (it reads the transcript and the result card)."""
    grants = api.VideoGrants(room_join=True, room=room, can_publish=False, can_subscribe=True, can_publish_data=False,
                             hidden=True)
    return (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(f"{WATCHER_PREFIX}{call_id}")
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
        self._phone_records: PhoneRecords | None = None
        self._endings: set[asyncio.Task] = set()

    def settings(self) -> Settings:
        return self._settings()

    def karachi_now(self) -> datetime:
        """The clock the job's own checks use (a deliver-by too soon)."""
        return self._clock()

    # --- the join pass

    async def join(self, raw: bytes) -> JoinPass:
        """A join pass for a new call, or Refused (409 busy, 400 bad request, 503 unavailable)."""
        if self.slot.busy:
            raise Refused(409, "busy", BUSY_TEXT)
        return await self._reserve(self._parse(self._json(raw)), None)

    async def phone_call(self, raw: bytes) -> JoinPass:
        """A watcher's pass for a new phone call to a saved phone, or Refused as join()."""
        if self.slot.busy:
            raise Refused(409, "busy", BUSY_TEXT)
        body = self._json(raw)
        request = self._parse(body)
        purpose = JOB_PHONES.get(request.job_id)
        if purpose is None:
            raise Refused(400, "bad_request", "This job does not phone anybody.")
        try:
            phone = find_phone(load_phones(self.settings().phones_path), body.get("phone_id"), purpose)
        except PhonesError as exc:
            logger.error(f"Phone calls are unavailable: {exc}")
            raise Refused(503, "unavailable", UNAVAILABLE_TEXT) from None
        if phone is None:
            raise Refused(400, "bad_request", PICK_PHONE_TEXT)
        if phone.host is None and not self.settings().sip_host:
            logger.error(f"Saved phone {phone.id} is a number and ORDER_AGENT_SIP_HOST is not set")
            raise Refused(503, "unavailable", UNAVAILABLE_TEXT)
        return await self._reserve(request, phone)

    def page_phones(self, job_id: str) -> list[dict]:
        """The saved phones this job may call, by id and name; none when there are none or the file is broken."""
        purpose = JOB_PHONES.get(job_id)
        if purpose is None:
            return []
        try:
            phones = load_phones(self.settings().phones_path)
        except PhonesError as exc:
            logger.error(f"The page offers no phone calls: {exc}")
            return []
        return [{"id": p.id, "name": p.name} for p in phones if p.purpose == purpose]

    async def _reserve(self, request: CallRequest, phone: SavedPhone | None) -> JoinPass:
        """Takes the slot, creates the room and the agent's dispatch, and issues the page's pass."""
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
        if phone is not None:
            reservation.record = self._records().open(
                call_id, phone, job_id=request.job_id, choice_id=request.choice_id,
                attempts_allowed=settings.phone_attempts)
        try:
            token = (join_token if phone is None else watcher_token)(settings, call_id, room)
            await self._open_call(settings, request, call_id, room, phone)
        except Exception as exc:
            logger.error(f"LiveKit call {call_id} not set up ({type(exc).__name__}); slot released")
            self._close_record(reservation, FAULT)
            self._clear(reservation)
            await self._delete_room(room)
            raise Refused(503, "unavailable", UNAVAILABLE_TEXT) from None
        logger.info(f"LiveKit call {call_id} reserved ({request.job_id}{', by phone' if phone else ''})")
        self._start_timer(self._expire(reservation))
        return JoinPass(url=settings.livekit_url, token=token, room=room, call_id=call_id)

    @staticmethod
    def _json(raw: bytes) -> Any:
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            raise Refused(400, "bad_request", "The call request is not valid JSON.") from None

    def _parse(self, body: Any) -> CallRequest:
        try:
            return self.registry.parse_request(body, self._clock())
        except ValueError as exc:
            logger.warning(f"Join request refused: {exc}")
            raise Refused(400, "bad_request", str(exc)) from None

    async def _open_call(self, settings: Settings, request: CallRequest, call_id: str, room: str,
                         phone: SavedPhone | None) -> None:
        metadata = {"call_id": call_id, "job_id": request.job_id, "choice_id": request.choice_id,
                    "fields": request.fields}
        new_room = api.CreateRoomRequest(
            name=room, empty_timeout=ROOM_EMPTY_TIMEOUT_SECS, max_participants=ROOM_MAX_PARTICIPANTS)
        if phone is not None:
            metadata["phone_id"] = phone.id
            # LiveKit closes a room that has only an agent in it: here that is normal until the phone is answered.
            alone = (settings.phone_attempts * settings.phone_ring_secs
                     + (settings.phone_attempts - 1) * settings.phone_retry_secs + PHONE_ROOM_SPARE_SECS)
            new_room = api.CreateRoomRequest(name=room, empty_timeout=alone, departure_timeout=alone,
                                             max_participants=PHONE_ROOM_MAX_PARTICIPANTS)
        lk = self._api_factory(settings)
        try:
            await lk.room.create_room(new_room)
            await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(
                agent_name=settings.livekit_name, room=room, metadata=json.dumps(metadata)))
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
        self._start_timer(self._watch(current))
        return True

    def call_ended(self, call_id: str, room: str, outcome: str = "", report: str = "") -> bool:
        """Frees the slot when this is the current call; an unknown or already-ended call is ignored. A phone call's
        room goes first, so its line is released before the next call starts."""
        current = self.reservation
        if current is None or current.call_id != call_id or current.room != room or current.state == "ending":
            if report and self._phone_records is not None:
                self._phone_records.late_report(call_id, outcome, report)
            return False
        logger.info(f"LiveKit call {call_id} ended")
        if current.record is None:
            self._clear(current)
            return True
        self._records().close(current.record, outcome=outcome, report=report)
        task = asyncio.ensure_future(self._end_phone_call(current))
        self._endings.add(task)
        task.add_done_callback(self._endings.discard)
        return True

    # --- phone calls: status, cancelling, the record

    def _records(self) -> PhoneRecords:
        if self._phone_records is None:
            self._phone_records = phone_records(self.settings())
        return self._phone_records

    def _close_record(self, reservation: CallReservation, how_ended: str) -> None:
        if reservation.record is not None:
            self._records().close(reservation.record, how_ended=how_ended)

    def phone_status(self, call_id: str, room: str, status: str, attempt: int, result: str, detail: str) -> bool:
        """The agent's status post; False when this is not the current call (then it must not dial)."""
        current = self.reservation
        if (current is None or current.record is None or current.state != "active" or current.call_id != call_id
                or current.room != room):
            return False
        self._records().status(current.record, status, attempt, result, detail)
        return True

    def phone_view(self, call_id: str) -> dict | None:
        """What the page shows of a phone call, during it and after it; None for any other id."""
        record = self._records().current(call_id)
        if record is None:
            return None
        attempts = record["attempts"]
        return {
            "phone": record["phone"]["name"], "step": record["step"],
            "attempt": len(attempts), "attempts": record["attempts_allowed"],
            "result": record["result"] or (attempts[-1]["result"] if attempts else ""),
            "how_ended": record["how_ended"], "outcome": record["outcome"],
        }

    async def cancel_phone_call(self, call_id: str) -> dict | None:
        """Stops a phone call at any point; what the page shows then (a call already over keeps its result)."""
        current = self.reservation
        if current is not None and current.call_id == call_id and current.record is not None:
            if current.state != "ending":
                logger.info(f"Phone call {call_id} cancelled from the page")
                self._close_record(current, CANCELLED)
                await self._end_phone_call(current)
            else:
                await current.ended.wait()
        return self.phone_view(call_id)

    async def _end_phone_call(self, reservation: CallReservation) -> None:
        """Deletes the room (the phone is hung up, or stops ringing), then frees the slot. The record is closed."""
        reservation.state = "ending"  # from now on the agent's status posts are refused
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()
        self._timer = None
        try:
            await asyncio.wait_for(self._delete_room(reservation.room), ROOM_DELETE_SECS)
        except asyncio.TimeoutError:
            logger.warning("Room not deleted in time")
        finally:
            self._clear(reservation)
            reservation.ended.set()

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
            self._close_record(reservation, FAULT)
            self._clear(reservation)
            await self._delete_room(reservation.room)

    async def _watch(self, reservation: CallReservation) -> None:
        """The active call's liveness checks (the safety net behind call-end)."""
        elapsed, empties, wait = 0.0, 0, FIRST_CHECK_SECS
        while True:
            await self._sleep(wait)
            elapsed += wait
            wait = RECHECK_SECS
            if self.reservation is not reservation:
                return
            state = await self._room_state(reservation)
            if self.reservation is not reservation or reservation.state == "ending":
                return
            empties = empties + 1 if state == "empty" else 0
            if empties >= EMPTY_CHECKS:
                how_ended = FAULT
                logger.warning(f"LiveKit call {reservation.call_id}: no call-end and the room has no call; "
                               "room deleted, slot released")
            elif elapsed >= CEILING_SECS:
                how_ended = "time_limit"
                logger.warning(f"LiveKit call {reservation.call_id}: started {CEILING_SECS / 60:.0f} minutes ago "
                               f"(room {state}); ending it: room deleted, slot released")
            else:
                continue
            if reservation.record is not None:
                self._close_record(reservation, how_ended)
                await self._end_phone_call(reservation)
                return
            self._timer = None  # this task: _clear must not cancel it before the room is deleted
            await self._delete_room(reservation.room)  # the agent's session closes with it and posts call-end
            self._clear(reservation)
            return

    async def _room_state(self, reservation: CallReservation) -> Literal["in_use", "empty", "unknown"]:
        """empty: the room is gone, or has no agent or no caller in it; in_use: both are there; unknown: LiveKit
        cannot be asked. The page watching a phone call is not its caller, and until the phone is answered no
        caller is needed."""
        record = reservation.record
        caller_needed = record is None or record.step == ANSWERED
        try:
            lk = self._api_factory(self.settings())
        except Exception as exc:
            logger.warning(f"LiveKit not asked about room ({type(exc).__name__})")
            return "unknown"
        try:
            found = await lk.room.list_participants(api.ListParticipantsRequest(room=reservation.room))
            kinds = [p.kind == api.ParticipantInfo.Kind.AGENT for p in found.participants
                     if not p.identity.startswith(WATCHER_PREFIX)]
            return "in_use" if any(kinds) and not (caller_needed and all(kinds)) else "empty"
        except api.ServerError as exc:
            if exc.code == api.ServerErrorCode.NOT_FOUND:
                return "empty"
            logger.warning(f"LiveKit room check failed ({exc.code})")
            return "unknown"
        except Exception as exc:
            logger.warning(f"LiveKit room check failed ({type(exc).__name__})")
            return "unknown"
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
            if isinstance(exc, api.ServerError) and exc.code == api.ServerErrorCode.NOT_FOUND:
                return  # the agent deleted it when it hung up
            logger.warning(f"Room not deleted ({type(exc).__name__})")
        finally:
            await lk.aclose()


def phone_records(settings: Settings) -> PhoneRecords:
    return PhoneRecords(settings.reports_dir / "phone")


def close_left_open_records(settings: Callable[[], Settings] = load_settings) -> None:
    """At the web app's start: the phone calls it did not see the end of are closed as a fault (spec 012 US5)."""
    phone_records(settings()).close_left_open()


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


class _CallStart:
    """The checks both ways of starting a call share, then ``start`` with the request's body."""

    def __init__(self, calls: LiveKitCalls) -> None:
        self.calls = calls

    async def start(self, raw: bytes) -> JoinPass:
        raise NotImplementedError

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("method") != "POST":
            await _respond(scope, send, 405, "text/plain; charset=utf-8", b"Method not allowed",
                           extra=[(b"allow", b"POST")])
            return
        content_type = (_header(scope, b"content-type") or b"").split(b";")[0].strip().lower()
        if content_type != b"application/json":
            await _respond(scope, send, 415, "text/plain; charset=utf-8", JSON_ONLY_TEXT)
            return
        if self.calls.slot.busy:  # before reading the body, as the Pipecat /start guard
            await _respond_json(scope, send, 409, {"error": "busy", "message": BUSY_TEXT})
            return
        raw = await read_body(receive)
        if raw is None:
            await _respond_json(scope, send, 413, {"error": "bad_request", "message": TOO_LARGE_TEXT})
            return
        try:
            join_pass = await self.start(raw)
        except Refused as refused:
            await _respond_json(scope, send, refused.status, refused.body)
            return
        await _respond_json(scope, send, 200, asdict(join_pass))

class JoinApi(_CallStart):
    """POST /api/livekit/join -> 200 JoinPass, or 400/409/413/503 {"error", "message"} (contracts/join-pass.md);
    415 (plain text) unless the body is sent as application/json, which a page on another site cannot do without a
    CORS preflight the app never answers."""

    async def start(self, raw: bytes) -> JoinPass:
        return await self.calls.join(raw)


class PhoneCallApi(_CallStart):
    """POST /api/livekit/phone-call: the join request plus {"phone_id"}, the same answers (spec 012). The pass only
    lets the page watch."""

    async def start(self, raw: bytes) -> JoinPass:
        return await self.calls.phone_call(raw)


class PhoneCallItemApi:
    """/api/livekit/phone-call/{call_id}: GET how the call is going or went, DELETE to cancel it or hang it up; both
    answer 200 with LiveKitCalls.phone_view, or 404."""

    def __init__(self, calls: LiveKitCalls) -> None:
        self.calls = calls

    async def __call__(self, scope, receive, send) -> None:
        call_id = scope.get("path_params", {}).get("call_id", "")
        if scope.get("method") == "GET":
            view = self.calls.phone_view(call_id)
        elif scope.get("method") == "DELETE":
            view = await self.calls.cancel_phone_call(call_id)
        else:
            await _respond(scope, send, 405, "text/plain; charset=utf-8", b"Method not allowed",
                           extra=[(b"allow", b"GET, DELETE")])
            return
        if view is None:
            await _respond_json(scope, send, 404, {"error": "not_found", "message": "There is no such phone call."})
            return
        await _respond_json(scope, send, 200, view)


# --- the agent's callbacks (contracts/agent-callbacks.md)

TOKEN_HEADER = b"x-order-agent-token"


def _header(scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value
    return None


class _Internal:
    """Shared checks for /internal/livekit/*: POST only, never through the proxy (an X-Forwarded-For header), and the
    shared token compared in constant time; no token configured refuses everything."""

    def __init__(self, calls: LiveKitCalls) -> None:
        self.calls = calls

    def _allowed(self, scope) -> bool:
        if _header(scope, b"x-forwarded-for") is not None:
            return False
        expected = self.calls.settings().internal_token
        given = _header(scope, TOKEN_HEADER)
        if not expected or given is None:
            return False
        return hmac.compare_digest(given, expected.encode("utf-8"))

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("method") != "POST":
            await _respond(scope, send, 405, "text/plain; charset=utf-8", b"Method not allowed",
                           extra=[(b"allow", b"POST")])
            return
        if not self._allowed(scope):
            logger.warning(f"Internal LiveKit callback refused on {scope.get('path', '')}")
            await _respond_json(scope, send, 403, {"error": "forbidden"})
            return
        raw = await read_body(receive)
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        status, data = self.handle({k: v for k, v in body.items() if isinstance(v, str)})
        await _respond_json(scope, send, status, data)

    def handle(self, body: dict) -> tuple[int, dict]:
        raise NotImplementedError


class InternalCallStart(_Internal):
    """POST /internal/livekit/call-start -> 200 {"ok": true} for the reserved call, else 409 {"error": "not_current"}."""

    def handle(self, body: dict) -> tuple[int, dict]:
        if self.calls.call_started(body.get("call_id", ""), body.get("room", ""), body.get("job_id", "")):
            return 200, {"ok": True}
        return 409, {"error": "not_current"}


class InternalPhoneStatus(_Internal):
    """POST /internal/livekit/phone-status {"call_id", "room", "status", "attempt", "result", "detail"} -> 200, or 409
    {"error": "not_current"}: the agent then stops and dials nothing more; 400 for a status it cannot mean."""

    def handle(self, body: dict) -> tuple[int, dict]:
        status, attempt, result = body.get("status", ""), body.get("attempt", ""), body.get("result", "")
        if status not in PHONE_STEPS or not attempt.isdecimal() or result not in ("", *ATTEMPT_RESULTS):
            return 400, {"error": "bad_request"}
        taken = self.calls.phone_status(body.get("call_id", ""), body.get("room", ""), status, int(attempt), result,
                                        body.get("detail", "")[:60])
        return (200, {"ok": True}) if taken else (409, {"error": "not_current"})


class InternalCallEnd(_Internal):
    """POST /internal/livekit/call-end -> always 200 {"ok": true}; frees the slot when it is the current call."""

    def handle(self, body: dict) -> tuple[int, dict]:
        if self.calls.call_ended(body.get("call_id", ""), body.get("room", ""), body.get("outcome", ""),
                                 body.get("report", "")):
            logger.info(f"Call outcome {body.get('outcome', '')!r}, report {body.get('report', '')!r}")
        return 200, {"ok": True}


# --- the page and its data

PAGE_DIR = Path(__file__).resolve().parent / "page"

_PAGE_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    # livekit-client 2.26.3's own ES module build, served from here rather than a CDN (vendor/LICENSES.txt)
    "vendor/livekit-client.esm.mjs": "text/javascript; charset=utf-8",
    "vendor/LICENSES.txt": "text/plain; charset=utf-8",
}
_NO_CACHE = b"no-cache"
_IMMUTABLE = b"public, max-age=31536000, immutable"


class LiveKitPageFile:
    """GET /livekit (the page) and /livekit/{name} (only the names in _PAGE_FILES; anything else is 404)."""

    def __init__(self, name: str | None = None) -> None:
        self.name = name

    async def __call__(self, scope, receive, send) -> None:
        name = self.name or scope.get("path_params", {}).get("name", "") or "index.html"
        content_type = _PAGE_FILES.get(name)
        if content_type is None:
            await _respond(scope, send, 404, "text/plain; charset=utf-8", b"Not found")
            return
        cache = _IMMUTABLE if name.startswith("vendor/") else _NO_CACHE
        await _respond(scope, send, 200, content_type, (PAGE_DIR / name).read_bytes(), cache)


class JobsApi:
    """GET /api/livekit/jobs: every job's pre-call panel (contracts/page-data.md), with ``phones`` (id and name) for a
    job that can call a saved phone."""

    def __init__(self, calls: LiveKitCalls) -> None:
        self.calls = calls

    async def __call__(self, scope, receive, send) -> None:
        try:
            jobs = self.calls.registry.page_data(self.calls.karachi_now())
            for job in jobs:
                if phones := self.calls.page_phones(job["job_id"]):
                    job["phones"] = phones
        except (ValueError, OSError) as exc:
            logger.error(f"Jobs not loaded: {exc}")
            await _respond_json(scope, send, 500,
                                {"error": "jobs_unavailable", "message": "The jobs could not be loaded"}, _NO_CACHE)
            return
        await _respond_json(scope, send, 200, jobs, _NO_CACHE)


def _cached_settings() -> Callable[[], Settings]:
    cache: list[Settings] = []

    def get() -> Settings:
        if not cache:
            cache.append(load_settings())  # read on first use, not at import (bot.py's tests import this module)
        return cache[0]

    return get


def register_livekit(app, calls: LiveKitCalls | None = None, restaurants_dir: Path = Path("restaurants")) -> None:
    """Add the LiveKit page, its APIs and the agent's internal callbacks to a FastAPI app (the Pipecat runner's),
    once. The Pipecat page at / and /client/ are untouched; both stacks share CALL_SLOT."""
    if any(isinstance(getattr(route, "endpoint", None), LiveKitPageFile) for route in app.router.routes):
        return
    calls = calls or LiveKitCalls(_cached_settings(), JobRegistry(restaurants_dir))
    add = app.router.add_route
    add("/livekit", LiveKitPageFile("index.html"), methods=["GET"], include_in_schema=False)
    add("/livekit/{name:path}", LiveKitPageFile(), methods=["GET"], include_in_schema=False)
    add("/api/livekit/jobs", JobsApi(calls), methods=["GET"], include_in_schema=False)
    add("/api/livekit/join", JoinApi(calls), methods=["POST"], include_in_schema=False)
    add("/api/livekit/phone-call", PhoneCallApi(calls), methods=["POST"], include_in_schema=False)
    add("/api/livekit/phone-call/{call_id}", PhoneCallItemApi(calls), methods=["GET", "DELETE"],
        include_in_schema=False)
    add("/internal/livekit/phone-status", InternalPhoneStatus(calls), methods=["POST"], include_in_schema=False)
    add("/internal/livekit/call-start", InternalCallStart(calls), methods=["POST"], include_in_schema=False)
    add("/internal/livekit/call-end", InternalCallEnd(calls), methods=["POST"], include_in_schema=False)
