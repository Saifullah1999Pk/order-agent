"""The LiveKit agent server: one AgentServer with one entrypoint, explicit dispatch only (spec 011, research R1/R9,
contracts/agent-callbacks.md, FR-013).

The web app creates each call's room and a dispatch to the agent's name (settings.livekit_name) whose metadata is the call request
({"call_id", "job_id", "choice_id", "fields"}); a SIP dispatch rule could set the same metadata. For each job request
the server asks the web app first (call-start): only the call that holds the one-call slot is accepted. The
entrypoint builds the job from the metadata and starts the call; however the call ends (normal end, the caller left,
an error, the agent shutting down) the job's shutdown callback writes a call_dropped report if none exists and
tells the web app (call-end), so the slot is freed.

When the metadata also names a saved phone ("phone_id", spec 012), the agent phones it: the dialler rings it, with its
retries, and only an answered phone gets a conversation.

A customer who phones the help line is already ringing in a room LiveKit made; that dispatch comes from the line's rule
({"phone_in": job, "choice_id"}, phone/line.py). Here the web app is asked for the slot (phone-in, instead of call-start).
Without it the room is deleted at once, in this process: the caller hears the busy signal.

Each process loads Whisper, Kokoro, Silero VAD and the turn detector once (setup_fnc), and only one idle process is
kept (LiveKit's default would load the speech models once per CPU).
"""

from __future__ import annotations

import asyncio
import functools
import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from loguru import logger

from order_agent.config import Settings, load_settings
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.callbacks import WebAppCallbacks
from order_agent.heads.livekit.cart import connector_view
from order_agent.heads.livekit.live_session import MODELS_KEY, start_live_session
from order_agent.heads.livekit.phone.dialer import Dialer
from order_agent.heads.livekit.phone.line import PHONE_IN
from order_agent.heads.livekit.phone.logs import hide_callers
from order_agent.heads.livekit.phone.phones import PhonesError, SavedPhone, find_phone, load_phones, staff_phone
from order_agent.heads.livekit.phone.records import HANDED_OVER
from order_agent.heads.livekit.phone.results import ANSWERED, FAULT, NO_ANSWER, fault_text
from order_agent.heads.livekit.phone.rooms import free_room as free_livekit_room
from order_agent.heads.livekit.phone.rooms import incoming_call_id
from order_agent.heads.livekit.session_factory import check_stt, load_speech_models, recogniser_line
from order_agent.heads.shared.call_request import karachi_now
from order_agent.jobs.registry import CallRequest, JobRegistry


CALL_START_SECS = 20.0  # by then the greeting is over
CHECK_IN_SECS = 5.0  # on a phone call; the web app gives an agent up after 20 s without one


def read_dispatch(metadata: str, registry: JobRegistry) -> tuple[str, CallRequest]:
    """The call id and the validated call request in a dispatch's metadata; ValueError when either is missing or
    invalid. The deliver-by time is not re-checked against the clock: the web app did that when it issued the pass,
    and a time that was fine a second ago must not refuse the call now."""
    try:
        data = json.loads(metadata) if metadata else None
    except ValueError:
        raise ValueError("the dispatch metadata is not JSON") from None
    if not isinstance(data, dict):
        raise ValueError("the dispatch metadata is not a call request")
    call_id = data.get("call_id")
    if not isinstance(call_id, str) or not call_id:
        raise ValueError("the dispatch metadata has no call_id")
    return call_id, registry.parse_request(data, None)


def _is_phone_in(metadata: str) -> bool:
    """Whether a dispatch, valid or not, is a customer's call: their phone is ringing then."""
    try:
        data = json.loads(metadata)
    except (TypeError, ValueError):
        return False
    return isinstance(data, dict) and PHONE_IN in data


def read_phone_in(metadata: str, room: str, registry: JobRegistry) -> tuple[str, CallRequest]:
    """read_dispatch for a customer's call, whose id follows from its room."""
    data = json.loads(metadata)
    request = registry.parse_request({"job_id": data[PHONE_IN], "choice_id": data.get("choice_id")}, None)
    return incoming_call_id(room), request


def read_phone_id(metadata: str) -> str | None:
    """The saved phone a (valid) dispatch asks to call; None for a browser call."""
    phone_id = json.loads(metadata).get("phone_id")
    return phone_id if isinstance(phone_id, str) else None


async def open_phone_line(ctx: Any, settings: Settings) -> Any:
    from order_agent.heads.livekit.phone.live import PhoneLine

    return await PhoneLine.open(ctx, settings)


def preload_turn_detector() -> None:
    """The local v1-mini end-of-turn model's weights, once per process."""
    import livekit.local_inference as local_inference

    local_inference.init_eot()


def no_load() -> float:
    """What LiveKit is told of this machine's load. LiveKit passes over an agent that reports a high one, and a second
    caller would ring unheard instead of getting the busy signal. The web app's one-call slot is the limit."""
    return 0.0


class SpareProcess:
    """LiveKit starts the next call's process, which loads the speech models, the moment a call takes the waiting one. That
    is when the new call needs the processor most, so the spare waits a little (through the SDK's own setting for it)."""

    def __init__(self, agent_server: Any, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._agent_server = agent_server
        self._sleep = sleep
        self._again: asyncio.Task | None = None
        self._told = False

    def hold(self) -> None:
        if self._again is not None:
            self._again.cancel()
        if not self._keep(0):
            return

        async def again() -> None:
            await self._sleep(CALL_START_SECS)
            self._keep(1)

        self._again = asyncio.ensure_future(again())

    def _keep(self, processes: int) -> bool:
        """The SDK has no public way to say so. Without this one the spare process starts at once: no call needs it."""
        try:
            self._agent_server._proc_pool.set_target_idle_processes(processes)
            return True
        except Exception as exc:
            if not self._told:
                self._told = True
                logger.warning(f"The spare process cannot be held back with this LiveKit version ({type(exc).__name__})")
            return False


@dataclass
class _PhoneCall:
    """What has to be stopped when a phone call's job ends."""

    check_in: asyncio.Task | None = None
    dialer: Dialer | None = None
    line: Any = None  # phone/live.py's PhoneLine
    result_posted: bool = False  # of an incoming call that was not answered
    posting: asyncio.Task | None = None  # the post that says it is answered


class CallServer:
    """The agent server's three hooks, with what they need injected (tests pass fakes)."""

    def __init__(
        self,
        settings: Settings,
        *,
        registry: JobRegistry | None = None,
        callbacks: Any = None,
        start_session: Callable[[Any, CallSession, Settings], Awaitable[None]] = start_live_session,
        open_line: Callable[[Any, Settings], Awaitable[Any]] = open_phone_line,
        free_room: Callable[[Settings, str], Awaitable[None]] = free_livekit_room,
        clock: Callable[[], datetime] = karachi_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self.registry = registry or JobRegistry()
        self.registry.check()  # a broken shop package stops the agent here, with its message (spec 015 FR-009)
        self.callbacks = callbacks or WebAppCallbacks.from_settings(settings)
        self._start_session = start_session
        self._open_line = open_line
        self._free_room = free_room
        self._clock = clock
        self._sleep = sleep
        self.accepted: Callable[[], None] = lambda: None  # a call is about to take the waiting process

    async def on_request(self, req: Any) -> None:
        """Accept the job only when the metadata is a valid call request and the web app says it is the current
        call (call-start 200); otherwise reject it, so no call starts. Once call-start was answered with anything
        but a clear 409 (another call), the app may hold the slot for this call: if the job is then not run (the
        accept fails, or it is rejected) call-end is posted at once, so the slot is not held until the app's safety
        net frees it."""
        room, phone_in = req.room.name, _is_phone_in(req.job.metadata)
        try:
            call_id, request = self._read(req.job.metadata, room)
        except ValueError as exc:
            logger.warning(f"Job request rejected: {exc}")
            if phone_in:
                await self._turn_away(room)
            await req.reject()
            return
        if phone_in:
            status = await self.callbacks.phone_in(room, request.job_id, request.choice_id)
        else:
            status = await self.callbacks.call_start_status(call_id, room, request.job_id)
        if status == 200:
            if phone_in or read_phone_id(req.job.metadata) is not None:  # on a browser call nobody waits for a greeting
                self.accepted()
            try:
                await req.accept(name="Agent")
            except Exception:
                logger.exception("The job could not be accepted; freeing the call's slot")
                await self._free(call_id, room)
            return
        if phone_in:
            await self._turn_away(room)
        try:
            await req.reject()
        except Exception:
            logger.exception("The job could not be rejected")
        if status != 409:
            await self._free(call_id, room)

    def _read(self, metadata: str, room: str) -> tuple[str, CallRequest]:
        if _is_phone_in(metadata):
            return read_phone_in(metadata, room, self.registry)
        return read_dispatch(metadata, self.registry)

    async def _turn_away(self, room: str) -> None:
        """A phone that rings and will not be answered: deleting its room gives the caller the busy signal."""
        try:
            await self._free_room(self.settings, room)
        except Exception as exc:
            logger.error(f"A caller could not be turned away: {fault_text(exc)}")

    async def _free(self, call_id: str, room: str) -> None:
        try:
            await self.callbacks.call_end(call_id, room, "no_report", "")
        except Exception:
            logger.exception("Could not post call-end")

    async def entrypoint(self, ctx: Any) -> None:
        room = ctx.room.name
        try:
            call_id, request = self._read(ctx.job.metadata, room)
        except ValueError as exc:
            logger.error(f"Call not started: {exc}")
            ctx.shutdown(reason="bad call request")
            return
        calls: list[CallSession] = []
        phone_id = read_phone_id(ctx.job.metadata)
        phone_in = _is_phone_in(ctx.job.metadata)
        phone_call = _PhoneCall() if phone_in or phone_id is not None else None

        async def ended() -> None:
            if phone_call is not None:
                await self._hang_up(phone_call, room)
            if phone_in and not calls and not phone_call.result_posted:  # the caller gave up first, at whatever moment
                await self.callbacks.phone_status(call_id, room, "finished", attempt=1, result=NO_ANSWER)
            with_a_person = phone_call is not None and phone_call.line is not None and phone_call.line.handed_over
            await self._ended(calls[0] if calls else None, call_id, room, HANDED_OVER if with_a_person else "")

        ctx.add_shutdown_callback(ended)  # before the job is built: however the job ends, call-end is posted
        if phone_in:
            await self._incoming_call(ctx, call_id, request, calls, phone_call)
            return
        if phone_call is not None:
            await self._phone_call(ctx, call_id, request, phone_id, calls, phone_call)
            return
        try:
            call = self._new_call(request, connector_view(request.job_id, ctx.room, call_id))
        except Exception:
            logger.exception("Call not started: the job could not be built")
            ctx.shutdown(reason="bad call request")
            return
        calls.append(call)
        logger.info(f"LiveKit call {call_id} starting ({request.job_id})")
        try:
            await self._start_session(ctx, call, self.settings)
        except Exception:
            logger.exception("The call could not be started")
            ctx.shutdown(reason="call setup failed")

    def _new_call(self, request: CallRequest, view: dict[str, Any] | None = None) -> CallSession:
        job = self.registry.create(request, self._clock(), view)
        return CallSession(job, reports_dir=self.settings.reports_dir, now=self._clock())

    async def _phone_call(self, ctx: Any, call_id: str, request: CallRequest, phone_id: str,
                          calls: list[CallSession], phone_call: _PhoneCall) -> None:
        """Dials the saved phone and, once it is answered, holds the conversation. ``calls`` gets the conversation then
        and not before, so a call nobody answered writes no report."""
        post = functools.partial(self.callbacks.phone_status, call_id, ctx.room.name)
        attempt = 0

        async def post_attempt(status: str, **values: Any) -> int | None:
            nonlocal attempt
            attempt = values["attempt"]
            return await post(status, **values)

        async def note(result: str, detail: str = "") -> None:
            await post("finished", attempt=attempt, result=result, detail=detail)

        phone_call.check_in = asyncio.ensure_future(self._check_in(post, ctx, phone_call))
        try:
            phone = find_phone(load_phones(self.settings.phones_path), phone_id, "restaurant")
            if phone is None:
                raise ValueError("the phone is not saved")
            self._new_call(request)  # a job that cannot be built must not ring anybody's phone
            line = phone_call.line = await self._open_line(ctx, self.settings)
            dialer = phone_call.dialer = Dialer(lambda: line.dial(phone), post_attempt, attempts=self.settings.phone_attempts,
                            retry_secs=self.settings.phone_retry_secs, sleep=self._sleep)
            line.watch(ringing=dialer.ringing, gone=dialer.cancel)
        except Exception as exc:
            logger.error(f"Phone call not started: {fault_text(exc)}")
            await note(FAULT)
            ctx.shutdown(reason="phone call not started")
            return
        logger.info(f"LiveKit call {call_id} phones {phone.name}")
        result = await dialer.run()
        if result != ANSWERED:
            ctx.shutdown(reason=f"phone call: {result}")
            return
        try:
            call = self._new_call(request)  # its clock starts now, not when the first attempt was made
            calls.append(call)
            await line.talk(call, note)
        except Exception as exc:
            logger.error(f"The phone was answered but the conversation could not be started: {fault_text(exc)}")
            await note(ANSWERED, FAULT)
            ctx.shutdown(reason="call setup failed")

    async def _incoming_call(self, ctx: Any, call_id: str, request: CallRequest, calls: list[CallSession],
                             phone_call: _PhoneCall) -> None:
        """Answers a customer's call once the agent is ready to speak; it rings until then. ``calls`` gets the conversation
        only if they are still there."""
        post = functools.partial(self.callbacks.phone_status, call_id, ctx.room.name)

        async def note(result: str, detail: str = "") -> None:
            phone_call.result_posted = True
            await post("finished", attempt=1, result=result, detail=detail)

        def answered() -> None:
            calls.append(call)
            logger.info(f"Phone call {call_id} is answered ({request.job_id})")
            phone_call.posting = asyncio.ensure_future(post(ANSWERED, attempt=1))

        phone_call.check_in = asyncio.ensure_future(self._check_in(post, ctx, phone_call))
        try:
            line = phone_call.line = await self._open_line(ctx, self.settings)
            caller = await line.caller()
            if caller is None:
                logger.info(f"Phone call {call_id}: the caller gave up before it was answered")
                ctx.shutdown(reason="the caller gave up")
                return
            view: dict[str, Any] = {"speaks_first": True}  # people who phone expect to be greeted
            if (staff := self._staff_phone()) is not None:
                view["reach_person"] = lambda words: line.hand_over(staff, words, post)
            call = self._new_call(request, view)
            await line.answer(call, note, caller, answered)
        except Exception as exc:
            logger.error(f"The phone call could not be answered: {fault_text(exc)}")
            await (note(ANSWERED, FAULT) if calls else note(FAULT))
            ctx.shutdown(reason="call setup failed")

    def _staff_phone(self) -> SavedPhone | None:
        """Who callers are handed over to, if anybody can be."""
        try:
            staff = staff_phone(load_phones(self.settings.phones_path))
        except PhonesError as exc:
            logger.error(f"Callers cannot be handed over: {exc}")
            return None
        if staff is not None and staff.host is None and not self.settings.sip_host:
            logger.error(f"Staff phone {staff.id} is a number and ORDER_AGENT_SIP_HOST is not set; nobody is handed over")
            return None
        return staff

    async def _check_in(self, post: Callable[..., Awaitable[int | None]], ctx: Any, phone_call: _PhoneCall) -> None:
        """Tells the web app that this phone call is alive, until the job ends; its 409 ends the call. No answer (it
        restarts) changes nothing."""
        while await post("alive") != 409:
            await self._sleep(CHECK_IN_SECS)
        logger.warning("The web app does not know this phone call any more; hanging up")
        if phone_call.dialer is not None:
            phone_call.dialer.cancel()
        ctx.shutdown(reason="not the current call")

    async def _hang_up(self, phone_call: _PhoneCall, room: str) -> None:
        """However the job ends, no phone stays connected with nobody on the line (FR-010)."""
        if phone_call.check_in is not None:
            phone_call.check_in.cancel()
        if phone_call.posting is not None:
            await asyncio.wait({phone_call.posting})
        try:
            if phone_call.line is not None:
                await phone_call.line.release()
            else:
                await self._free_room(self.settings, room)
        except Exception as exc:
            logger.error(f"The phone's room could not be deleted: {fault_text(exc)}")

    async def _ended(self, call: CallSession | None, call_id: str, room: str, outcome: str = "") -> None:
        """``outcome``: what the web app must hear whatever the report says, or if there is none."""
        if call is None:  # the job was never built
            await self.callbacks.call_end(call_id, room, "no_report", "")
            return
        try:
            await call.drop()  # a call_dropped report unless the call already wrote one
        except Exception:
            logger.exception("Could not write the call_dropped report")
        report = call.report
        outcome = outcome or getattr(report, "outcome", None) or "no_report"
        name = call.report_path.name if call.report_path is not None else ""
        await self.callbacks.call_end(call_id, room, outcome, name)


# --- module-level hooks for the AgentServer (a job process finds them by import)

_SERVER: CallServer | None = None
_SPARE: SpareProcess | None = None


def _call_server() -> CallServer:
    global _SERVER
    if _SERVER is None:
        _SERVER = CallServer(load_settings())
    return _SERVER


def prewarm(proc: Any) -> None:
    hide_callers()
    settings = load_settings()
    proc.userdata[MODELS_KEY] = load_speech_models(settings)  # Whisper, Kokoro, Silero VAD
    if settings.turn == "v1-mini":
        preload_turn_detector()


async def on_request(req: Any) -> None:
    server = _call_server()
    if _SPARE is not None:
        server.accepted = _SPARE.hold
    await server.on_request(req)


async def entrypoint(ctx: Any) -> None:
    await _call_server().entrypoint(ctx)


def build_server(settings: Settings) -> Any:
    from livekit.agents import AgentServer

    check_stt(settings)  # a setting this head cannot use is refused now, not in the first call
    logger.info(recogniser_line(settings))
    hide_callers()
    agent_server = AgentServer(
        ws_url=settings.livekit_url,
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
        num_idle_processes=1,
        load_threshold=math.inf,  # neither the agent's own limit nor LiveKit's choice may turn a caller away (no_load)
        load_fnc=no_load,
        setup_fnc=prewarm,
    )
    global _SPARE
    _SPARE = SpareProcess(agent_server)
    agent_server.rtc_session(entrypoint, agent_name=settings.livekit_name, on_request=on_request)
    return agent_server


def run() -> None:
    """`python -m order_agent.heads.livekit dev|start|download-files` (LiveKit's CLI)."""
    from livekit.agents import cli

    cli.run_app(build_server(load_settings()))
