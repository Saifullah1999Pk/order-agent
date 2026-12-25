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

A customer who phones the help line is already in a room LiveKit made, and no page is involved: the agent asks for the
slot at /internal/livekit/phone-in, and from then on it is a phone call like any other. When the agent has handed them over
to a person and left, nobody but this module knows of the call: it ends it as soon as one of the two phones has gone.

Plain ASGI callables (no FastAPI/Starlette import, as page_routes.py), and of LiveKit only livekit.api (the web
app must not load the agent framework). The join pass and the LiveKit secret are never logged.
"""

from __future__ import annotations

import asyncio
import contextlib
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
from order_agent.heads.livekit.phone.records import HANDED_OVER, PhoneRecord, PhoneRecords
from order_agent.heads.livekit.phone.results import ANSWERED, ATTEMPT_RESULTS, CANCELLED, FAULT, INCOMING
from order_agent.heads.livekit.phone.rooms import delete_room, incoming_call_id, incoming_room_prefix
from order_agent.heads.shared.call_request import karachi_now
from order_agent.heads.shared.call_slot import BUSY_TEXT, CALL_SLOT, CallSlot, read_body
from order_agent.jobs.registry import HELP_LINE, RESTAURANT_ORDER, TALK_TO_ORDER, CallRequest, JobRegistry

TOKEN_TTL = timedelta(seconds=60)
ROOM_EMPTY_TIMEOUT_SECS = 30
ROOM_MAX_PARTICIPANTS = 2  # the caller and the agent
PHONE_ROOM_MAX_PARTICIPANTS = 5  # the agent, the page (twice while it reconnects), the phone and one it replaces
ROOM_GONE_SECS = 30.0  # a phone call's room that cannot be deleted for this long is an error in the log
ROOM_RETRY_SECS = 15.0  # the longest wait between two tries, for as long as it takes
CANCEL_ANSWER_SECS = 5.0  # the page gets its answer by then
AGENT_END_SECS = 15.0  # how long a cancelled call's agent gets to stop dialling and say so
PHONE_TICK_SECS = 5.0
AGENT_SILENT_SECS = 20.0  # an agent on a phone call checks in every 5 s; after this long without it, it is gone
AGENT_START_SECS = 60.0  # before its first check-in: its process may still be loading the speech models
RECOVER_DELAY_SECS = 2.0  # by then a web app that could not get its port has stopped
PHONE_ROOM_SPARE_SECS = 60  # on top of the longest time a phone call can have only the agent in its room
WATCHER_PREFIX = "watcher-"  # the page's identity on a phone call
JOB_PHONES = {RESTAURANT_ORDER: "restaurant"}  # the jobs that phone somebody, and the purpose of the phones they call
PHONE_IN_JOBS = (HELP_LINE,)  # the jobs customers can phone
LIST_SECS = 5.0  # LiveKit has this long to list its rooms
ALIVE = "alive"
PHONE_STEPS = (ALIVE, "dialling", "ringing", ANSWERED, "waiting_retry", "finished")  # the agent's status posts
STAFF_STEPS = ("staff_dialling", "staff_finished", "handed_over")  # the same, when it hands a customer over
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
    # Phone calls: the room is gone and the slot free; the agent said its call is over; its check-ins.
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    agent_done: asyncio.Event = field(default_factory=asyncio.Event)
    checked_in: bool = False
    silent_secs: float = 0.0
    handed_over: bool = False  # the agent has said that the caller is with a person
    agent_left: bool = False  # and has then said its call-end: from now on the call is ours alone


def livekit_api(settings: Settings) -> Any:
    return api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret)


def join_token(settings: Settings, call_id: str, room: str, *, can_publish_data: bool = False) -> str:
    """The caller's pass for one room. ``can_publish_data``: only a talk-to-order page, which answers the agent's
    add-to-cart request (spec 015 research R2); every other job's caller sends no data."""
    grants = api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True,
                             can_publish_data=can_publish_data)
    return (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(f"caller-{call_id}")  # cart.CALLER_PREFIX: the agent asks this identity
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


def phone_in_request(registry: JobRegistry, job_id: str, choice_id: str) -> CallRequest:
    """What a call to the help line asks for; ValueError when customers cannot phone that job, or it has no such choice."""
    if job_id not in PHONE_IN_JOBS:
        raise ValueError(f"customers cannot phone this job: {job_id!r}")
    return registry.parse_request({"job_id": job_id, "choice_id": choice_id})


def check_phone_in(job_id: str, choice_id: str) -> None:
    """phone_in_request with the server's own files, before a line is set up for it."""
    phone_in_request(JobRegistry(), job_id, choice_id)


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
        self._tasks: set[asyncio.Task] = set()
        self.recover_wanted = False  # set by register_livekit(recover=True): a real start, not a test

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
            if phone is None:
                token = join_token(settings, call_id, room, can_publish_data=request.job_id == TALK_TO_ORDER)
            else:
                token = watcher_token(settings, call_id, room)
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
        room goes first, so its line is released before the next call starts. A browser call's room is deleted after
        the slot is freed: the agent has left, and the page learns the call is over only when its room goes."""
        current = self.reservation
        if current is None or current.call_id != call_id or current.room != room or current.state == "ending":
            if current is not None and current.call_id == call_id:
                current.agent_done.set()
            if report:
                self._records().late_report(call_id, outcome, report)
            return False
        logger.info(f"LiveKit call {call_id} ended")
        if current.record is None:  # a browser call: its page is still in the room and hears the end when it goes
            self._clear(current)
            self._spawn(self._delete_room(current.room))
            return True
        if current.handed_over and outcome == HANDED_OVER:  # only the agent's part is over
            current.agent_left = True
            self._records().keep_report(current.record, outcome, report)
            return True
        if current.handed_over:  # it never heard our answer: to the agent nobody was handed over
            self._take_back(current)
        self._records().close(current.record, outcome=outcome, report=report)
        self._end_phone_call(current, wait_for_agent=False)
        return True

    # --- a customer phones the help line

    def phone_in(self, room: str, job_id: str, choice_id: str) -> bool:
        """The slot for a customer's call, which is ringing in ``room``: False when another call has it, and the caller
        must then hear the busy signal (the call is recorded too). Refused: not a call to our line."""
        if not room.startswith(f"{incoming_room_prefix(self.settings())}_"):
            raise Refused(400, "bad_request", "This is not a call to the help line.")
        try:
            request = phone_in_request(self.registry, job_id, choice_id)
        except ValueError as exc:
            raise Refused(400, "bad_request", str(exc)) from None
        call_id = incoming_call_id(room)
        current = self.reservation
        if current is not None and current.call_id == call_id:
            return current.state == "active"  # LiveKit offered it to the agent again
        if self._records().find(call_id) is not None:
            return False  # it was refused or is over, and its room is about to go
        if not self.slot.try_acquire():
            self._records().busy(call_id, job_id=request.job_id, choice_id=request.choice_id)
            logger.info(f"Phone call {call_id} came in while another call was running: busy")
            return False
        now = self._now()
        self.reservation = CallReservation(call_id, room, request.job_id, "active", now, started_at=now)
        self.reservation.record = self._records().open_incoming(
            call_id, job_id=request.job_id, choice_id=request.choice_id)
        logger.info(f"Phone call {call_id} came in ({request.job_id})")
        self._start_timer(self._watch(self.reservation))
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
        """The agent's status post, or its check-in ("alive"); False when this is not the current call: the agent must
        then hang up and not dial."""
        current = self.reservation
        if (current is None or current.record is None or current.state != "active" or current.call_id != call_id
                or current.room != room):
            return False
        current.checked_in, current.silent_secs = True, 0.0
        if status in STAFF_STEPS:
            self._staff_status(current, status, result, detail)
        elif status != ALIVE:
            self._records().status(current.record, status, attempt, result, detail)
        return True

    def _staff_status(self, current: CallReservation, status: str, result: str, detail: str) -> None:
        """Handing a customer over to a person; ``detail`` of staff_dialling is the saved phone's id. Refused: not a call
        that can be handed over, or no such staff phone; nothing is dialled then."""
        records = self._records()
        if current.record.direction != INCOMING:
            raise Refused(400, "bad_request", "Only a customer can be handed over.")
        if status == "staff_dialling":
            try:
                staff = find_phone(load_phones(self.settings().phones_path), detail, "staff")
            except PhonesError:
                staff = None
            if staff is None:
                raise Refused(400, "bad_request", "There is no such staff phone.")
            records.staff_rings(current.record, staff)
        elif status == "staff_finished":
            self._take_back(current)  # if we took the call over, the agent has not heard so and goes on with it
            records.staff_finished(current.record, result, detail)
        else:
            current.handed_over = True
            records.hand_over(current.record)
            logger.info(f"Phone call {current.call_id} is handed over to a person")

    def _take_back(self, current: CallReservation) -> None:
        current.handed_over = False
        self._records().take_back(current.record)

    def phone_view(self, call_id: str) -> dict | None:
        """What the page shows of a phone call, during it and after it; None for any other id. It is ``finished`` only
        when its line is down and the next call may start; from the end of the conversation until then it is ``ending``."""
        record = self._records().current(call_id)
        if record is None:
            return None
        attempts, step = record["attempts"], record["step"]
        current = self.reservation is not None and self.reservation.call_id == call_id
        if step == "finished" and (current or record["state"] != "finished"):
            step = "ending"
        return {
            "phone": record["phone"]["name"], "step": step,
            "attempt": len(attempts), "attempts": record["attempts_allowed"],
            "result": record["result"] or (attempts[-1]["result"] if attempts else ""),
            "how_ended": record["how_ended"], "outcome": record["outcome"],
        }

    async def cancel_phone_call(self, call_id: str) -> dict | None:
        """Stops a phone call at any point; what the page shows then (a call already over keeps its result). It answers
        within a few seconds, also when the line takes longer to come down: the page goes on asking."""
        current = self.reservation
        if current is not None and current.call_id == call_id and current.record is not None:
            if current.state != "ending":
                logger.info(f"Phone call {call_id} cancelled from the page")
                self._close_record(current, CANCELLED)
                self._end_phone_call(current, wait_for_agent=current.state == "active")
            await self._within(current.ended, CANCEL_ANSWER_SECS)
        return self.phone_view(call_id)

    def _end_phone_call(self, reservation: CallReservation, *, wait_for_agent: bool) -> None:
        """Takes the line down, then frees the slot. The record is closed already. ``wait_for_agent``: the agent may be
        dialling at this moment, which would open the room again: wait until it has stopped, then make sure."""
        reservation.state = "ending"  # from now on the agent's status posts are refused
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()
        self._timer = None

        async def take_down() -> None:
            await self._until_gone(reservation.room)
            if wait_for_agent:
                await self._within(reservation.agent_done, AGENT_END_SECS)
                await self._until_gone(reservation.room)
            self._clear(reservation)
            reservation.ended.set()

        self._spawn(take_down())

    async def _until_gone(self, room: str) -> None:
        """Until LiveKit says that the room is gone: a phone in it may still be connected, so nothing else may start."""
        waited, wait, reported = 0.0, 1.0, False
        while not await self._delete_room(room):
            if waited >= ROOM_GONE_SECS and not reported:
                reported = True
                logger.error(f"A call's room could not be deleted for {waited:.0f} s: a phone may still be connected. "
                             "No call can start until it is gone; still trying")
            await self._sleep(wait)
            waited += wait
            wait = min(wait * 2, ROOM_RETRY_SECS)

    async def _within(self, event: asyncio.Event, secs: float) -> None:
        """Waits for ``event``, at most ``secs``."""
        waits = {asyncio.ensure_future(event.wait()), asyncio.ensure_future(self._sleep(secs))}
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for unfinished in waits:
                unfinished.cancel()

    def _spawn(self, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- calls the last web app left behind

    def recover(self) -> None:
        """Once, after a real start: every record still open gets its room deleted and is closed as a fault, and no call
        starts before that. Only a web app that serves requests may do it: a second one that cannot get the port must
        not touch the calls of the first (review M7)."""
        if not self.recover_wanted:
            return
        self.recover_wanted = False
        left = self._records().left_open()
        if not left:
            return
        held = self.slot.try_acquire()

        async def finish() -> None:
            try:
                for record in left:
                    if self.settings().livekit_configured and (room := await self._left_room(record)) is not None:
                        await self._until_gone(room)
                    self._records().close_left(record)
                logger.warning(f"{len(left)} phone call(s) from before the start were hung up; their records are closed")
            finally:
                if held:
                    self.slot.release()

        self._spawn(finish())

    async def _left_room(self, record: PhoneRecord) -> str | None:
        """The room of a call from before the start. LiveKit named an incoming call's, and the record does not say how: it
        is looked for, as long as it takes LiveKit to answer. None: there is none any more."""
        if record.direction != INCOMING:
            return f"call-{record.call_id}"
        wait = 1.0
        while True:
            try:
                lk = self._api_factory(self.settings())
                try:
                    found = await asyncio.wait_for(lk.room.list_rooms(api.ListRoomsRequest()), LIST_SECS)
                finally:
                    await lk.aclose()
                return next((r.name for r in found.rooms if incoming_call_id(r.name) == record.call_id), None)
            except Exception as exc:
                logger.warning(f"LiveKit did not list its rooms ({type(exc).__name__})")
            await self._sleep(wait)
            wait = min(wait * 2, ROOM_RETRY_SECS)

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
        if reservation.record is not None:
            await self._watch_phone_call(reservation)
            return
        elapsed, empties, wait = 0.0, 0, FIRST_CHECK_SECS
        while True:
            await self._sleep(wait)
            elapsed += wait
            wait = RECHECK_SECS
            if self.reservation is not reservation:
                return
            state = await self._room_state(reservation)
            if self.reservation is not reservation:
                return
            empties = empties + 1 if state == "empty" else 0
            if empties >= EMPTY_CHECKS:
                logger.warning(f"LiveKit call {reservation.call_id}: no call-end and the room has no call; "
                               "room deleted, slot released")
            elif elapsed >= CEILING_SECS:
                logger.warning(f"LiveKit call {reservation.call_id}: started {CEILING_SECS / 60:.0f} minutes ago "
                               f"(room {state}); ending it: room deleted, slot released")
            else:
                continue
            self._timer = None  # this task: _clear must not cancel it before the room is deleted
            await self._delete_room(reservation.room)  # the agent's session closes with it and posts call-end
            self._clear(reservation)
            return

    async def _watch_phone_call(self, reservation: CallReservation) -> None:
        """An agent that stops checking in is gone, and whoever is on the phone must not be left alone on the line;
        the room checks and the 30-minute limit are those of a browser call."""
        elapsed, empties, why = 0.0, 0, ""
        while not why:
            await self._sleep(PHONE_TICK_SECS)
            elapsed += PHONE_TICK_SECS
            reservation.silent_secs += PHONE_TICK_SECS
            if elapsed >= CEILING_SECS:
                why = f"started {CEILING_SECS / 60:.0f} minutes ago"
            elif reservation.handed_over and (reservation.agent_left or reservation.silent_secs >= AGENT_SILENT_SECS):
                if await self._phones_there(reservation) in (0, 1):
                    why = "one of the two has hung up"
            elif reservation.silent_secs >= (AGENT_SILENT_SECS if reservation.checked_in else AGENT_START_SECS):
                why = f"the agent has not checked in for {reservation.silent_secs:.0f} s"
            elif elapsed % RECHECK_SECS == 0:
                empties = empties + 1 if await self._room_state(reservation) == "empty" else 0
                if empties >= EMPTY_CHECKS:
                    why = "no call-end and the room has no call"
            if self.reservation is not reservation or reservation.state == "ending":
                return
        logger.log("INFO" if reservation.handed_over else "WARNING",
                   f"Phone call {reservation.call_id}: {why}; ending it")
        over_time = elapsed >= CEILING_SECS
        if reservation.handed_over:
            record = reservation.record
            self._records().close(record, outcome=record.outcome, report=record.report,
                                  how_ended="time_limit" if over_time else HANDED_OVER)
        else:
            self._close_record(reservation, "time_limit" if over_time else FAULT)
        self._end_phone_call(reservation, wait_for_agent=over_time)

    async def _room_state(self, reservation: CallReservation) -> Literal["in_use", "empty", "unknown"]:
        """empty: the room is gone, or has no agent or no caller in it; in_use: both are there; unknown: LiveKit
        cannot be asked. The page watching a phone call is not its caller, and until the phone is answered no
        caller is needed."""
        record = reservation.record
        caller_needed = record is None or record.step == ANSWERED
        found = await self._participants(reservation.room)
        if found is None:
            return "unknown"
        kinds = [p.kind == api.ParticipantInfo.Kind.AGENT for p in found if not p.identity.startswith(WATCHER_PREFIX)]
        return "in_use" if any(kinds) and not (caller_needed and all(kinds)) else "empty"

    async def _phones_there(self, reservation: CallReservation) -> int | None:
        """How many phones are on the line; None: LiveKit cannot be asked."""
        found = await self._participants(reservation.room)
        return None if found is None else sum(p.kind == api.ParticipantInfo.Kind.SIP for p in found)

    async def _participants(self, room: str) -> list | None:
        """Who is in the room, nobody when it is gone; None: LiveKit cannot be asked."""
        try:
            lk = self._api_factory(self.settings())
        except Exception as exc:
            logger.warning(f"LiveKit not asked about room ({type(exc).__name__})")
            return None
        try:
            found = await asyncio.wait_for(lk.room.list_participants(api.ListParticipantsRequest(room=room)), LIST_SECS)
            return list(found.participants)
        except api.ServerError as exc:
            if exc.code == api.ServerErrorCode.NOT_FOUND:
                return []
            logger.warning(f"LiveKit room check failed ({exc.code})")
        except Exception as exc:
            logger.warning(f"LiveKit room check failed ({type(exc).__name__})")
        finally:
            await lk.aclose()
        return None

    def _clear(self, reservation: CallReservation) -> None:
        if self.reservation is not reservation:
            return
        self.reservation = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.slot.release()

    async def _delete_room(self, room: str) -> bool:
        """True: LiveKit says the room is gone (also when it was not there)."""
        try:
            lk = self._api_factory(self.settings())
        except Exception as exc:
            logger.warning(f"Room not deleted ({type(exc).__name__})")
            return False
        try:
            return await delete_room(lk, room)
        finally:
            await lk.aclose()


def phone_records(settings: Settings) -> PhoneRecords:
    return PhoneRecords(settings.reports_dir / "phone")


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


def _from_another_site(scope) -> bool:
    """A browser says which site's page sends a POST or DELETE (Origin); ours is the one the request was sent to. A
    request without Origin does not come from a page."""
    origin = _header(scope, b"origin")
    return origin is not None and origin.partition(b"://")[2].lower() != (_header(scope, b"host") or b"").lower()


async def _refuse_other_site(scope, send) -> None:
    await _respond_json(scope, send, 403, {"error": "forbidden", "message": "This page may not do that."})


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
        if _from_another_site(scope):
            await _refuse_other_site(scope, send)
            return
        content_type = (_header(scope, b"content-type") or b"").split(b";")[0].strip().lower()
        if content_type != b"application/json":
            await _respond(scope, send, 415, "text/plain; charset=utf-8", JSON_ONLY_TEXT)
            return
        self.calls.recover()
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
        self.calls.recover()
        call_id = scope.get("path_params", {}).get("call_id", "")
        if scope.get("method") == "GET":
            view = self.calls.phone_view(call_id)
        elif scope.get("method") == "DELETE":
            if _from_another_site(scope):
                await _refuse_other_site(scope, send)
                return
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
        self.calls.recover()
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


class InternalPhoneIn(_Internal):
    """POST /internal/livekit/phone-in {"room", "job_id", "choice_id"}: a customer's call rings in this room -> 200, it has
    the slot (no call-start follows); 409 {"error": "busy"}: hang up, they hear busy; 400: not a call to our line."""

    def handle(self, body: dict) -> tuple[int, dict]:
        try:
            taken = self.calls.phone_in(body.get("room", ""), body.get("job_id", ""), body.get("choice_id", ""))
        except Refused as refused:
            logger.error(f"Incoming phone call refused: {refused}")
            return refused.status, refused.body
        return (200, {"ok": True}) if taken else (409, {"error": "busy"})


class InternalPhoneStatus(_Internal):
    """POST /internal/livekit/phone-status {"call_id", "room", "status", "attempt", "result", "detail"} -> 200, or 409
    {"error": "not_current"}: the agent then hangs up and dials nothing more; 400 for a status it cannot mean.
    The status ``alive`` is its check-in, which changes nothing in the record."""

    def handle(self, body: dict) -> tuple[int, dict]:
        status, attempt, result = body.get("status", ""), body.get("attempt", ""), body.get("result", "")
        if status not in (*PHONE_STEPS, *STAFF_STEPS) or not attempt.isdecimal() or result not in ("", *ATTEMPT_RESULTS):
            return 400, {"error": "bad_request"}
        try:
            taken = self.calls.phone_status(body.get("call_id", ""), body.get("room", ""), status, int(attempt), result,
                                            body.get("detail", "")[:60])
        except Refused as refused:
            return refused.status, refused.body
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


SHOP_DIR = PAGE_DIR / "shop"  # spec 015: the demo shop page and the talk-to-order widget
_SHOP_FILES = {
    "shop.js": "text/javascript; charset=utf-8",
    "shop.css": "text/css; charset=utf-8",
    "widget.js": "text/javascript; charset=utf-8",
}


def _shop_choice(calls: LiveKitCalls, shop_id: str) -> dict | None:
    choices = calls.registry.descriptor(TALK_TO_ORDER).page_data(calls.karachi_now())["choices"]
    return next((c for c in choices if c["id"] == shop_id), None)


class ShopPage:
    """GET /shop/{shop_id}: a made-up shop's page with its own cart and the talk-to-order widget (404 for another id)."""

    def __init__(self, calls: LiveKitCalls) -> None:
        self.calls = calls

    async def __call__(self, scope, receive, send) -> None:
        shop_id = scope.get("path_params", {}).get("shop_id", "")
        try:
            known = _shop_choice(self.calls, shop_id) is not None
        except (ValueError, OSError) as exc:
            logger.error(f"Shops not loaded: {exc}")
            known = False
        if not known:
            await _respond(scope, send, 404, "text/plain; charset=utf-8", b"Not found")
            return
        await _respond(scope, send, 200, "text/html; charset=utf-8", (SHOP_DIR / "index.html").read_bytes(), _NO_CACHE)


class ShopFile:
    """GET /shop-files/{name}: only the names in _SHOP_FILES."""

    async def __call__(self, scope, receive, send) -> None:
        name = scope.get("path_params", {}).get("name", "")
        content_type = _SHOP_FILES.get(name)
        if content_type is None:
            await _respond(scope, send, 404, "text/plain; charset=utf-8", b"Not found")
            return
        await _respond(scope, send, 200, content_type, (SHOP_DIR / name).read_bytes(), _NO_CACHE)


class ShopApi:
    """GET /api/shop/{shop_id}: the shop's catalogue and facts, as the talk-to-order job's page data has it. The
    demo page takes its own prices from here (FR-006)."""

    def __init__(self, calls: LiveKitCalls) -> None:
        self.calls = calls

    async def __call__(self, scope, receive, send) -> None:
        shop_id = scope.get("path_params", {}).get("shop_id", "")
        try:
            shop = _shop_choice(self.calls, shop_id)
        except (ValueError, OSError) as exc:
            logger.error(f"Shops not loaded: {exc}")
            await _respond_json(scope, send, 500, {"error": "shops_unavailable", "message": "The shop could not be loaded"},
                                _NO_CACHE)
            return
        if shop is None:
            await _respond_json(scope, send, 404, {"error": "not_found", "message": "There is no such shop"}, _NO_CACHE)
            return
        await _respond_json(scope, send, 200, shop, _NO_CACHE)


class JobsApi:
    """GET /api/livekit/jobs: every job's pre-call panel (contracts/page-data.md), with ``phones`` (id and name) for a
    job that can call a saved phone."""

    def __init__(self, calls: LiveKitCalls) -> None:
        self.calls = calls

    async def __call__(self, scope, receive, send) -> None:
        try:
            self.calls.recover()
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


def _recover_after_start(app, calls: LiveKitCalls) -> None:
    """Calls calls.recover() soon after the app has started. uvicorn starts the app before it opens the port, and stops
    it at once when it cannot: hence the delay. A request that is served before that proves the port too."""
    before = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(started):
        async def later() -> None:
            await asyncio.sleep(RECOVER_DELAY_SECS)
            calls.recover()

        async with before(started) as state:
            task = asyncio.ensure_future(later())
            try:
                yield state
            finally:
                task.cancel()

    calls.recover_wanted = True
    app.router.lifespan_context = lifespan


def register_livekit(app, calls: LiveKitCalls | None = None, restaurants_dir: Path = Path("restaurants"),
                     *, recover: bool = False) -> None:
    """Add the LiveKit page, its APIs and the agent's internal callbacks to a FastAPI app (the Pipecat runner's),
    once. The Pipecat page at / and /client/ are untouched; both stacks share CALL_SLOT. ``recover``: this is a real
    start, so phone calls an earlier web app left behind are hung up."""
    if any(isinstance(getattr(route, "endpoint", None), LiveKitPageFile) for route in app.router.routes):
        return
    calls = calls or LiveKitCalls(_cached_settings(), JobRegistry(restaurants_dir))
    if recover:
        _recover_after_start(app, calls)
    add = app.router.add_route
    add("/livekit", LiveKitPageFile("index.html"), methods=["GET"], include_in_schema=False)
    add("/livekit/{name:path}", LiveKitPageFile(), methods=["GET"], include_in_schema=False)
    add("/api/livekit/jobs", JobsApi(calls), methods=["GET"], include_in_schema=False)
    add("/shop/{shop_id}", ShopPage(calls), methods=["GET"], include_in_schema=False)
    add("/shop-files/{name}", ShopFile(), methods=["GET"], include_in_schema=False)
    add("/api/shop/{shop_id}", ShopApi(calls), methods=["GET"], include_in_schema=False)
    add("/api/livekit/join", JoinApi(calls), methods=["POST"], include_in_schema=False)
    add("/api/livekit/phone-call", PhoneCallApi(calls), methods=["POST"], include_in_schema=False)
    add("/api/livekit/phone-call/{call_id}", PhoneCallItemApi(calls), methods=["GET", "DELETE"],
        include_in_schema=False)
    add("/internal/livekit/phone-status", InternalPhoneStatus(calls), methods=["POST"], include_in_schema=False)
    add("/internal/livekit/phone-in", InternalPhoneIn(calls), methods=["POST"], include_in_schema=False)
    add("/internal/livekit/call-start", InternalCallStart(calls), methods=["POST"], include_in_schema=False)
    add("/internal/livekit/call-end", InternalCallEnd(calls), methods=["POST"], include_in_schema=False)
