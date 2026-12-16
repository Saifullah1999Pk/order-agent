"""The agent's end of an outgoing phone call on a live LiveKit room (spec 012 T008): everything slow is ready before the
phone rings, so the conversation starts the moment it is answered, linked to the phone and not to the page that
watches. Whatever way the phone leaves, the call is over."""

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
from order_agent.heads.livekit.phone.phones import SavedPhone
from order_agent.heads.livekit.phone.results import ANSWERED, VOICEMAIL, fault_text
from order_agent.heads.livekit.phone.rooms import free_room as free_livekit_room
from order_agent.heads.livekit.phone.voicemail import VoicemailScreen

CALL_STATUS = "sip.callStatus"  # LiveKit's attribute on a phone's participant: dialing, ringing, active, hangup
PHONE_JOIN_SECS = 5.0  # an answered phone is in the room already, unless it hung up again
SILENCE_SECS = 120.0  # no recognised words from the phone for this long (nobody there, hold music): the call ends
REQUEST_END_SECS = 5.0  # a dial request whose room was deleted fails within this time, or is given up
LAST_WORDS_SECS = 0.7  # speech that was played here is still on its way to the phone


class Note(Protocol):
    """Tells the web app what an answered call turned out to be."""

    async def __call__(self, result: str, detail: str = "") -> object: ...


def phone_room_options() -> room_io.RoomOptions:
    return room_io.RoomOptions(participant_identity=PHONE_IDENTITY, close_on_disconnect=True,
                               participant_kinds=[rtc.ParticipantKind.PARTICIPANT_KIND_SIP])


class LineWatch:
    """What only a phone call has to notice about the far end, from its recognised words: a voicemail (hang up without a
    word, FR-006) and nobody speaking for a long time (say goodbye and hang up)."""

    def __init__(self, call: CallSession, note: Note,
                 *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._call = call
        self._note = note
        self._screen = VoicemailScreen()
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
        room = self._ctx.room
        hung_up = False

        def left(participant: Any) -> None:
            nonlocal hung_up
            if participant.identity == PHONE_IDENTITY and not hung_up:
                hung_up = True
                logger.info("The phone hung up")
                self._ctx.shutdown(reason="the phone hung up")

        room.on("participant_disconnected", left)
        try:
            await asyncio.wait_for(self._ctx.wait_for_participant(
                identity=PHONE_IDENTITY, kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP), PHONE_JOIN_SECS)
        except asyncio.TimeoutError:
            if not hung_up:
                self._ctx.shutdown(reason="the phone hung up")
            return
        watch = LineWatch(call, note)
        live = wire(self._ctx, call, self._settings, self._parts, delete_room=self.hang_up_phone, machine=watch.machine)
        watch.attach(live)
        live.session.on("user_input_transcribed", watch.transcribed)
        live.session.on("conversation_item_added", watch.item_added)
        live.session.on("user_state_changed", watch.caller_state)
        live.session.on("close", lambda _ev: watch.stop())
        await live.session.start(live.agent, room=room, room_options=phone_room_options())
        if not hung_up:
            live.bridge.channel_up()
            watch.start()

    async def hang_up_phone(self) -> None:
        """Deleting the room hangs up the phone, once it has played what was said last."""
        await self._sleep(LAST_WORDS_SECS)
        await self._ctx.delete_room()
