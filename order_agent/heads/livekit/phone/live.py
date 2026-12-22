"""The agent's end of a phone call on a live LiveKit room (spec 012 T008, T021). Everything slow is ready before the phone
rings, or before a customer's call is answered, so the conversation starts at once, linked to the phone and not to the page
that watches. Whatever way the phone leaves, the call is over.

A customer may be handed over to a person (T026): the staff phone is rung into the same room, and once somebody is there
the agent says who is waiting, tells the web app, and leaves the two alone. The line is then the web app's to take down."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from livekit import rtc
from livekit.agents.voice import room_io
from loguru import logger

from order_agent.config import Settings
from order_agent.controller.job import HandOver
from order_agent.controller.nudge import NudgeScheduler
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.live_session import LiveParts, LiveSession, prepare, wire
from order_agent.heads.livekit.phone import dialer
from order_agent.heads.livekit.phone.dialer import PHONE_IDENTITY, STAFF_IDENTITY
from order_agent.heads.livekit.phone.first_words import FirstWords, sounds_of
from order_agent.heads.livekit.phone.line import RING_SECS
from order_agent.heads.livekit.phone.phones import SavedPhone
from order_agent.heads.livekit.phone.results import (
    ANSWERED,
    CANCELLED,
    FAULT,
    NO_ANSWER,
    VOICEMAIL,
    failure_detail,
    fault_text,
    result_of,
)
from order_agent.heads.livekit.phone.rooms import free_room as free_livekit_room
from order_agent.heads.livekit.phone.rooms import hang_up as hang_up_one
from order_agent.heads.livekit.phone.voicemail import VoicemailScreen

CALL_STATUS = "sip.callStatus"  # LiveKit's attribute on a phone's participant: dialing, ringing, active, hangup
PHONE_JOIN_SECS = 5.0  # a phone that was answered, or that rings here, is in the room already, unless it hung up again
ANSWER_TICK_SECS = 0.05
SILENCE_SECS = 120.0  # no recognised words from the phone for this long (nobody there, hold music): the call ends
REQUEST_END_SECS = 5.0  # a dial request whose room was deleted fails within this time, or is given up
STAFF_RING_SECS = 25
STAFF_JOIN_SECS = 3.0  # a phone LiveKit says was answered is in the room by then
TAKE_OVER_SECS = 1.0  # between two tries to tell the web app that the call is its own
LAST_WORDS_SECS = 0.7  # speech that was played here is still on its way to the phone


class Note(Protocol):
    """Tells the web app what an answered call turned out to be."""

    async def __call__(self, result: str, detail: str = "") -> object: ...


async def make_sound(parts: LiveParts, text: str) -> list[rtc.AudioFrame]:
    from order_agent.heads.livekit.local_tts import line_frames

    return await line_frames(parts.models.kokoro, text)


def listen_to(participant: Any, parts: LiveParts) -> FirstWords:
    return FirstWords(sounds_of(participant, parts.models))


def phone_room_options(identity: str) -> room_io.RoomOptions:
    return room_io.RoomOptions(participant_identity=identity, close_on_disconnect=True,
                               participant_kinds=[rtc.ParticipantKind.PARTICIPANT_KIND_SIP])


class LineWatch:
    """What only a phone call has to notice about the far end, from its recognised words: a voicemail (hang up without a
    word, FR-006) and nobody speaking for a long time (say goodbye and hang up). ``they_called``: a customer phoned us, and
    so is a person from the start."""

    def __init__(self, call: CallSession, note: Note, *, they_called: bool = False,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._call = call
        self._note = note
        self._screen = VoicemailScreen()
        if they_called:
            self._screen.person()
        self._silence = NudgeScheduler(self._nobody_there, delay=SILENCE_SECS, sleep=sleep)
        self._live: LiveSession | None = None
        self._ending: asyncio.Task | None = None
        self._asked = False  # the agent has asked something and was not cut off
        self._answering = False  # the far end has started to speak since then
        self.person_answered = False

    def attach(self, live: LiveSession) -> None:
        self._live = live

    def start(self) -> None:
        self._silence.schedule()

    def stop(self) -> None:
        self._silence.cancel()

    def machine(self) -> bool:
        """The far end is a voicemail: nothing it says is answered."""
        return self._screen.found

    def item_added(self, ev: Any) -> None:
        """LiveKit's conversation_item_added event: what the agent said, once it was played."""
        item = ev.item
        if getattr(item, "type", None) == "message" and item.role == "assistant" and not item.interrupted:
            self._asked = self._asked or "?" in (item.text_content or "")

    def caller_state(self, ev: Any) -> None:
        """LiveKit's user_state_changed event. A recorded greeting talks over the agent or on past it; a person waits for
        the question and then answers."""
        if ev.new_state == "speaking" and self._asked:
            self._answering = True

    def transcribed(self, ev: Any) -> None:
        """LiveKit's user_input_transcribed event: it comes before the reply to the words is spoken."""
        if not ev.is_final or not ev.transcript.strip():
            return
        if self._silence.pending:
            self._silence.schedule()
        if self._screen.heard(ev.transcript):
            logger.info("A voicemail answered; hanging up without a message")
            self.stop()
            self._live.session.interrupt(force=True)
            self._ending = asyncio.ensure_future(self._end("Voicemail answered; no message was left.", VOICEMAIL))
        elif self._answering:
            self.person_answered = True  # the first real exchange: from now on nothing sounds like a voicemail
            self._screen.person()

    async def _nobody_there(self) -> None:
        if self._call.finished:
            return  # it is saying goodbye already
        logger.warning(f"No words from the phone for {SILENCE_SECS:.0f} s; ending the call")
        await self._end(f"Nobody spoke on the line for {SILENCE_SECS / 60:.0f} minutes.", ANSWERED, "silence",
                        goodbye=self._call.job.silence_line)

    async def _end(self, reason: str, result: str, detail: str = "", goodbye: str = "") -> None:
        await self._note(result, detail)
        if goodbye:
            try:
                self._live.session.say(goodbye, add_to_chat_ctx=False, allow_interruptions=False)
            except RuntimeError:
                logger.warning("The session is closing; no goodbye")
        try:
            await self._call.finish("call_dropped", reason)
        except Exception as exc:
            logger.error(f"Could not write the report; the call will still end ({fault_text(exc)})")
        await self._live.hooks.hangup()


class _CallerLeft(Exception):
    pass


class PhoneLine:
    def __init__(self, ctx: Any, settings: Settings, parts: LiveParts,
                 *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 free_room: Callable[[Settings, str], Awaitable[None]] = free_livekit_room,
                 hang_up: Callable[[Settings, str, str], Awaitable[None]] = hang_up_one) -> None:
        self._ctx = ctx
        self._free_room = free_room
        self._hang_up = hang_up  # one phone only
        self._call: CallSession | None = None  # the conversation, its session and its watch, from _start on
        self._live: LiveSession | None = None
        self._watch: LineWatch | None = None
        self._customer = ""  # the identity of the phone that called us
        self._stopping: asyncio.Future | None = None
        self._tries = 0  # of handing over
        self._handing_over = False  # the agent answers nobody meanwhile
        self._handed_over = False  # the web app has the line now
        self._caller_left = asyncio.Event()
        self._request: asyncio.Future | None = None  # the dialling under way at LiveKit
        self._settings = settings
        self._parts = parts
        self._sleep = sleep

    @classmethod
    async def open(cls, ctx: Any, settings: Settings) -> PhoneLine:
        """The models are loaded, a Gemini model is chosen and the room is connected: only the phone is missing."""
        parts = await prepare(ctx, settings)
        await ctx.connect()
        return cls(ctx, settings, parts)

    def watch(self, *, ringing: Callable[[], None], gone: Callable[[], None]) -> None:
        """``ringing``: the phone rings (perhaps more than once per attempt); ``gone``: the room was deleted."""

        def look(participant: Any) -> None:
            if participant.identity == PHONE_IDENTITY and participant.attributes.get(CALL_STATUS) == "ringing":
                ringing()

        room = self._ctx.room
        room.on("participant_connected", look)
        room.on("participant_attributes_changed", lambda _changed, participant: look(participant))
        room.on("disconnected", lambda *_reason: gone())

    async def dial(self, phone: SavedPhone) -> None:
        """One dialling. When it is cancelled the request to LiveKit goes on: release() sees to what becomes of it."""
        await self._dial(dialer.dial(self._settings, phone, self._ctx.room.name))

    async def _dial(self, dialling: Awaitable[None]) -> None:
        self._request = asyncio.ensure_future(dialling)
        self._request.add_done_callback(lambda done: done.cancelled() or done.exception())
        await asyncio.shield(self._request)

    @property
    def handed_over(self) -> bool:
        return self._handed_over

    async def release(self) -> None:
        """Nobody talks on this line any more: whatever is in the room or still on its way into it is hung up. A request
        that LiveKit takes after the room was deleted opens the room again, with the phone in it. After a handover two
        people do talk on it: it is left alone."""
        if self._handed_over:
            return
        room, request = self._ctx.room.name, self._request
        under_way = request is not None and not request.done()
        await self._free_room(self._settings, room)
        if under_way:
            await asyncio.wait({request}, timeout=REQUEST_END_SECS)
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
            await self._free_room(self._settings, room)

    async def talk(self, call: CallSession, note: Note) -> None:
        """The phone was answered: start the conversation."""
        hung_up = self._end_with(PHONE_IDENTITY)
        try:
            await asyncio.wait_for(self._ctx.wait_for_participant(
                identity=PHONE_IDENTITY, kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP), PHONE_JOIN_SECS)
        except asyncio.TimeoutError:
            if not hung_up():
                self._ctx.shutdown(reason="the phone hung up")
            return
        live, watch = await self._start(call, LineWatch(call, note), PHONE_IDENTITY)
        if not hung_up():
            live.bridge.channel_up()
            watch.start()

    async def caller(self) -> str | None:
        """The customer's phone that rings in this room; None: it has given up."""
        try:
            phone = await asyncio.wait_for(self._ctx.wait_for_participant(
                kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP), PHONE_JOIN_SECS)
        except (asyncio.TimeoutError, RuntimeError):  # RuntimeError: the room was closed
            return None
        return phone.identity

    async def answer(self, call: CallSession, note: Note, identity: str,
                     answered: Callable[[], object]) -> None:
        """Pick up a customer's call and start the conversation. LiveKit answers the phone because the session brings sound
        into the room; nothing is said before it has, and ``answered`` is called then. A caller who leaves before that, or
        whose phone never stops ringing, was not answered: there is no conversation and no report. The greeting's sound is
        made while the phone still rings, since nobody waits in silence for a fixed sentence."""
        self._customer = identity
        self._ctx.room.on("participant_connected", self._late_staff)
        hung_up = self._end_with(identity)
        opening = call.job.opening
        sound = await self._sound(opening.line) if opening is not None and opening.line else None
        live, watch = await self._start(call, LineWatch(call, note, they_called=True), identity, opening_sound=sound,
                                        ringing=True)
        if await self._connected(identity):
            live.bridge.answered = True
            answered()
            live.bridge.channel_up()
            watch.start()
        elif not hung_up():
            self._ctx.shutdown(reason="the phone was not connected")

    # --- handing over to a person

    async def hand_over(self, staff: SavedPhone, words: HandOver, post: Callable[..., Awaitable[int | None]]) -> bool:
        """Rings the staff phone into this room. True: a person is there, knows who is waiting, and the web app has taken the
        call over; the agent may go. False: nobody was free, and the caller is still with the agent."""
        self._handing_over = True
        self._watch.stop()
        self._live.session.input.set_audio_enabled(False)  # what the two say is not for us, nor for the LLM
        self._tries += 1
        try:
            return await self._connect_with(staff, words, functools.partial(post, attempt=self._tries))
        finally:
            if not self._handed_over:
                self._handing_over = False
                if not self._caller_left.is_set():
                    self._live.session.input.set_audio_enabled(True)
                    self._watch.start()

    async def _connect_with(self, staff: SavedPhone, words: HandOver, post: Callable[..., Awaitable[int | None]]) -> bool:
        introduction = asyncio.ensure_future(self._sound(words.introduction))
        dialled = False
        try:
            await self._unless_caller_leaves(self._say(words.wait))
            allowed = await self._unless_caller_leaves(post("staff_dialling", detail=staff.id))
            if allowed != 200:
                if allowed is None:  # it may have been noted there
                    await post("staff_finished", result=FAULT, detail="not confirmed")
                return False
            if self._caller_left.is_set():
                raise _CallerLeft
            dialled = True
            result, detail = await self._unless_caller_leaves(self._ring_and_introduce(staff, introduction, words, post))
        except _CallerLeft:
            result, detail = NO_ANSWER, CANCELLED
        except Exception as exc:
            logger.error(f"Handing over broke off: {fault_text(exc)}")
            result, detail = FAULT, type(exc).__name__
        finally:
            introduction.cancel()
        if self._handed_over:
            return True
        logger.info(f"Handing over: {result} ({detail})")
        if dialled:  # whoever is there, or may still be ringing, does not stay with the caller
            await self._hang_up_staff()
        await post("staff_finished", result=result, detail=detail)
        return False

    async def _ring_and_introduce(self, staff: SavedPhone, introduction: asyncio.Future, words: HandOver,
                                  post: Callable[..., Awaitable[int | None]]) -> tuple[str, str]:
        """The attempt's result and detail; ``answered`` only when the call is the web app's."""
        try:
            await self._dial(dialer.dial(self._settings, staff, self._ctx.room.name, identity=STAFF_IDENTITY,
                                         ring_secs=STAFF_RING_SECS))
        except Exception as exc:
            return result_of(exc), failure_detail(exc)
        if (phone := await self._joined(STAFF_IDENTITY)) is None:
            return NO_ANSWER, "left"
        listening = listen_to(phone, self._parts)
        try:
            verdict = await listening.verdict()
            if verdict != ANSWERED:
                return verdict, "silent" if verdict == NO_ANSWER else ""
            await self._say(words.introduction, await introduction)
            if listening.machine:
                return VOICEMAIL, ""
            return (ANSWERED, "") if await self._given_to_web_app(post) else (NO_ANSWER, "left")
        finally:
            try:
                await listening.stop()
            except Exception as exc:
                logger.warning(f"Listening to the staff phone did not end cleanly ({type(exc).__name__})")

    async def _hang_up_staff(self) -> None:
        try:
            await self._hang_up(self._settings, self._ctx.room.name, STAFF_IDENTITY)
        except Exception as exc:
            logger.error(f"The staff phone could not be hung up: {fault_text(exc)}")

    def _away(self) -> bool:
        return self._handing_over

    def _late_staff(self, participant: Any) -> None:
        """A request to LiveKit that broke off here may ring on there: whoever picks up then is hung up."""
        if participant.identity == STAFF_IDENTITY and not self._handing_over and not self._handed_over:
            self._stopping = asyncio.ensure_future(self._hang_up_staff())

    async def _unless_caller_leaves(self, work: Awaitable[Any]) -> Any:
        """The result of ``work``; _CallerLeft, with the work stopped, when the customer hangs up first."""
        task, left = asyncio.ensure_future(work), asyncio.ensure_future(self._caller_left.wait())
        try:
            await asyncio.wait({task, left}, return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                raise _CallerLeft
            return task.result()
        finally:
            for unfinished in (task, left):
                unfinished.cancel()
            await asyncio.gather(task, left, return_exceptions=True)

    async def _say(self, text: str, sound: list[rtc.AudioFrame] | None = None) -> None:
        """A fixed line that the agent finishes whatever anybody says meanwhile."""

        async def frames():
            for frame in sound:
                yield frame

        options = {"audio": frames()} if sound is not None else {}
        handle = self._live.session.say(text, allow_interruptions=False, add_to_chat_ctx=False, **options)
        self._call.add_line("agent", text)
        await handle.wait_for_playout()

    async def _joined(self, identity: str) -> Any:
        for _ in range(round(STAFF_JOIN_SECS / ANSWER_TICK_SECS)):
            if (phone := self._ctx.room.remote_participants.get(identity)) is not None:
                return phone
            await self._sleep(ANSWER_TICK_SECS)
        return None

    async def _given_to_web_app(self, post: Callable[..., Awaitable[int | None]]) -> bool:
        """The web app ends the call from now on. Until it says so the agent stays, or nobody would. False: one of the two
        has left meanwhile."""
        while self._both_there():
            if await post("handed_over", result=ANSWERED) == 200:
                self._handed_over = True
                logger.info("The caller is with a person now; the agent leaves")
                return True
            await self._sleep(TAKE_OVER_SECS)
        return False

    def _both_there(self) -> bool:
        return {self._customer, STAFF_IDENTITY} <= set(self._ctx.room.remote_participants)

    async def _sound(self, line: str) -> list[rtc.AudioFrame] | None:
        """None: it cannot be made beforehand, and is made when it is said."""
        try:
            return await make_sound(self._parts, line)
        except Exception as exc:
            logger.error(f"A fixed line could not be made beforehand: {fault_text(exc)}")
            return None

    async def _connected(self, identity: str) -> bool:
        """Whether LiveKit has connected the phone, as long as it lets it ring."""
        for _ in range(round(RING_SECS / ANSWER_TICK_SECS)):
            phone = self._ctx.room.remote_participants.get(identity)
            if phone is None:
                return False
            if phone.attributes.get(CALL_STATUS) == "active":
                return True
            await self._sleep(ANSWER_TICK_SECS)
        logger.warning("LiveKit has not connected the phone")
        return False

    def _end_with(self, identity: str) -> Callable[[], bool]:
        """The job ends when this phone leaves; the answer says whether it has."""
        gone = False

        def left(participant: Any) -> None:
            nonlocal gone
            if participant.identity == identity and not gone:
                gone = True
                logger.info("The phone hung up")
                self._ctx.shutdown(reason="the phone hung up")
                self._caller_left.set()  # which also ends a handover
                if self._handing_over:  # the staff phone must not ring on until the job has ended
                    self._stopping = asyncio.ensure_future(self.release())

        self._ctx.room.on("participant_disconnected", left)
        return lambda: gone

    async def _start(self, call: CallSession, watch: LineWatch, identity: str, *,
                     opening_sound: Any = None, ringing: bool = False) -> tuple[LiveSession, LineWatch]:
        """The session on this call, linked to this phone; it says nothing until the channel is up."""
        live = wire(self._ctx, call, self._settings, self._parts, delete_room=self.hang_up_phone,
                    machine=watch.machine, away=self._away, opening_sound=opening_sound)
        self._call, self._live, self._watch = call, live, watch
        live.bridge.answered = not ringing
        watch.attach(live)
        live.session.on("user_input_transcribed", watch.transcribed)
        live.session.on("conversation_item_added", watch.item_added)
        live.session.on("user_state_changed", watch.caller_state)
        live.session.on("close", lambda _ev: watch.stop())
        await live.session.start(live.agent, room=self._ctx.room, room_options=phone_room_options(identity))
        from order_agent.heads.livekit.call_recorder import start_recording

        await start_recording(self._ctx, live, call, self._settings)
        return live, watch

    async def hang_up_phone(self) -> None:
        """Deleting the room hangs up the phone, once it has played what was said last."""
        if self._handed_over:
            return
        await self._sleep(LAST_WORDS_SECS)
        await self._ctx.delete_room()
