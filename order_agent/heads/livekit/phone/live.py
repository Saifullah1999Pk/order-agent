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
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.live_session import LiveParts, prepare, wire
from order_agent.heads.livekit.phone import dialer
from order_agent.heads.livekit.phone.dialer import PHONE_IDENTITY
from order_agent.heads.livekit.phone.phones import SavedPhone

CALL_STATUS = "sip.callStatus"  # LiveKit's attribute on a phone's participant: dialing, ringing, active, hangup
PHONE_JOIN_SECS = 5.0  # an answered phone is in the room already, unless it hung up again
LAST_WORDS_SECS = 0.7  # speech that was played here is still on its way to the phone


class Note(Protocol):
    """Tells the web app what an answered call turned out to be."""

    async def __call__(self, result: str, detail: str = "") -> object: ...


def phone_room_options() -> room_io.RoomOptions:
    return room_io.RoomOptions(participant_identity=PHONE_IDENTITY, close_on_disconnect=True,
                               participant_kinds=[rtc.ParticipantKind.PARTICIPANT_KIND_SIP])


class PhoneLine:
    def __init__(self, ctx: Any, settings: Settings, parts: LiveParts,
                 *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._ctx = ctx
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
        await dialer.dial(self._settings, phone, self._ctx.room.name)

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
        live = wire(self._ctx, call, self._settings, self._parts, delete_room=self.hang_up_phone)
        await live.session.start(live.agent, room=room, room_options=phone_room_options())
        if not hung_up:
            live.bridge.channel_up()

    async def hang_up_phone(self) -> None:
        """Deleting the room hangs up the phone, once it has played what was said last."""
        await self._sleep(LAST_WORDS_SECS)
        await self._ctx.delete_room()
