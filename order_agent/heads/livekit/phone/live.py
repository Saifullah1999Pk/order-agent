"""The agent's end of a phone call on a live LiveKit room (spec 012 T008, T021). Everything slow is ready before the phone
rings, or before a customer's call is answered, so the conversation starts at once, linked to the phone and not to the page
that watches. Whatever way the phone leaves, the call is over."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from livekit import rtc
from livekit.agents.voice import room_io
from loguru import logger

from order_agent.config import Settings
from order_agent.controller.nudge import NudgeScheduler
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.live_session import LiveParts, LiveSession, prepare, wire
from order_agent.heads.livekit.phone import dialer
from order_agent.heads.livekit.phone.dialer import PHONE_IDENTITY
from order_agent.heads.livekit.phone.line import RING_SECS
from order_agent.heads.livekit.phone.phones import SavedPhone
from order_agent.heads.livekit.phone.results import ANSWERED, VOICEMAIL, fault_text
from order_agent.heads.livekit.phone.rooms import free_room as free_livekit_room
from order_agent.heads.livekit.phone.voicemail import VoicemailScreen

CALL_STATUS = "sip.callStatus"  # LiveKit's attribute on a phone's participant: dialing, ringing, active, hangup
PHONE_JOIN_SECS = 5.0  # a phone that was answered, or that rings here, is in the room already, unless it hung up again
ANSWER_TICK_SECS = 0.05
SILENCE_SECS = 120.0  # no recognised words from the phone for this long (nobody there, hold music): the call ends
REQUEST_END_SECS = 5.0  # a dial request whose room was deleted fails within this time, or is given up
LAST_WORDS_SECS = 0.7  # speech that was played here is still on its way to the phone


class Note(Protocol):
    """Tells the web app what an answered call turned out to be."""

    async def __call__(self, result: str, detail: str = "") -> object: ...


async def make_sound(parts: LiveParts, text: str) -> list[rtc.AudioFrame]:
    from order_agent.heads.livekit.local_tts import line_frames

    return await line_frames(parts.models.kokoro, text)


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
                        goodbye=self._call.job.unavailable_line)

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


class PhoneLine:
    def __init__(self, ctx: Any, settings: Settings, parts: LiveParts,
                 *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 free_room: Callable[[Settings, str], Awaitable[None]] = free_livekit_room) -> None:
        self._ctx = ctx
        self._free_room = free_room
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
        self._request = asyncio.ensure_future(dialer.dial(self._settings, phone, self._ctx.room.name))
        self._request.add_done_callback(lambda done: done.cancelled() or done.exception())
        await asyncio.shield(self._request)

    async def release(self) -> None:
        """Nobody talks on this line any more: whatever is in the room or still on its way into it is hung up. A request
        that LiveKit takes after the room was deleted opens the room again, with the phone in it."""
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
        whose phone never stops ringing, was not answered: there is no conversation and no report. The greeting's sound is made while the phone still rings, since
        nobody waits in silence for a fixed sentence."""
        hung_up = self._end_with(identity)
        opening = call.job.opening
        sound = await make_sound(self._parts, opening.line) if opening is not None and opening.line else None
        live, watch = await self._start(call, LineWatch(call, note, they_called=True), identity, opening_sound=sound,
                                        ringing=True)
        if await self._connected(identity):
            live.bridge.answered = True
            answered()
            live.bridge.channel_up()
            watch.start()
        elif not hung_up():
            self._ctx.shutdown(reason="the phone was not connected")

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

        self._ctx.room.on("participant_disconnected", left)
        return lambda: gone

    async def _start(self, call: CallSession, watch: LineWatch, identity: str, *,
                     opening_sound: Any = None, ringing: bool = False) -> tuple[LiveSession, LineWatch]:
        """The session on this call, linked to this phone; it says nothing until the channel is up."""
        live = wire(self._ctx, call, self._settings, self._parts, delete_room=self.hang_up_phone, machine=watch.machine,
                    opening_sound=opening_sound)
        live.bridge.answered = not ringing
        watch.attach(live)
        live.session.on("user_input_transcribed", watch.transcribed)
        live.session.on("conversation_item_added", watch.item_added)
        live.session.on("user_state_changed", watch.caller_state)
        live.session.on("close", lambda _ev: watch.stop())
        await live.session.start(live.agent, room=self._ctx.room, room_options=phone_room_options(identity))
        return live, watch

    async def hang_up_phone(self) -> None:
        """Deleting the room hangs up the phone, once it has played what was said last."""
        await self._sleep(LAST_WORDS_SECS)
        await self._ctx.delete_room()
