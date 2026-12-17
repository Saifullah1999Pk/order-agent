"""Dials a saved phone until it answers or there is no point in trying again (spec 012 US2, plan "Outgoing call").

Every step is posted to the web app, which writes the record and shows it on the page. The web app is also asked
before each dialling: its 409 means the tester cancelled (or the call is no longer the current one), and then nothing
is dialled, even if this process has not heard yet that the room is gone.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from livekit import api
from loguru import logger

from order_agent.config import Settings
from order_agent.heads.livekit.phone.phones import SavedPhone
from order_agent.heads.livekit.phone.results import ANSWERED, CANCELLED, FAULT, failure_detail, result_of, retried

PHONE_IDENTITY = "phone"  # the phone's participant in the call's room (the page knows it too)
STAFF_IDENTITY = "staff"  # the staff phone's, when a customer is handed over
CALLER_NAME = "orderagent"  # what the phone shows when the settings have no number of our own
MAX_CALL_SECS = 30 * 60  # LiveKit hangs up after this, even if every process of ours is gone
REQUEST_MARGIN_SECS = 15.0  # LiveKit answers a rung-out call a moment after the ringing time
DIALLING_TRIES = 3  # how often "may I dial?" is asked when the web app does not answer
ASK_AGAIN_SECS = 1.0
_ENCRYPTION = {"off": api.SIP_MEDIA_ENCRYPT_DISABLE, "allow": api.SIP_MEDIA_ENCRYPT_ALLOW,
               "require": api.SIP_MEDIA_ENCRYPT_REQUIRE}


def dial_request(settings: Settings, phone: SavedPhone, room: str, *, identity: str = PHONE_IDENTITY,
                 ring_secs: int | None = None) -> api.CreateSIPParticipantRequest:
    """The LiveKit request that rings this phone into the room. ValueError: a number, but no phone company is set."""
    if phone.host is not None:
        trunk = api.SIPOutboundConfig(hostname=phone.host, transport=api.SIP_TRANSPORT_UDP)
    elif settings.sip_host:
        trunk = api.SIPOutboundConfig(hostname=settings.sip_host, auth_username=settings.sip_user or "",
                                      auth_password=settings.sip_password or "")
    else:
        raise ValueError(f"saved phone {phone.id} is a number and ORDER_AGENT_SIP_HOST is not set")
    request = api.CreateSIPParticipantRequest(
        trunk=trunk, sip_call_to=phone.user, sip_number=settings.sip_from or CALLER_NAME, room_name=room,
        participant_identity=identity, participant_name=phone.name, hide_phone_number=True,
        wait_until_answered=True,
        media_encryption=_ENCRYPTION[settings.sip_encryption],
    )
    request.ringing_timeout.seconds = ring_secs or settings.phone_ring_secs
    request.max_call_duration.seconds = MAX_CALL_SECS
    return request


async def dial(settings: Settings, phone: SavedPhone, room: str, *, identity: str = PHONE_IDENTITY,
               ring_secs: int | None = None) -> None:
    """One dialling: returns when the phone is answered, raises LiveKit's error when it is not. Without the SDK's
    failover, which would repeat the request, and so ring the phone again, on a server error."""
    lk = api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret, failover=False)
    try:
        await lk.sip.create_sip_participant(
            dial_request(settings, phone, room, identity=identity, ring_secs=ring_secs),
            timeout=(ring_secs or settings.phone_ring_secs) + REQUEST_MARGIN_SECS)
    finally:
        await lk.aclose()


class PostStatus(Protocol):
    """Tells the web app; its HTTP status (200 taken, 409 not the current call), or None when it did not answer."""

    async def __call__(self, status: str, *, attempt: int = 0, result: str = "", detail: str = "") -> int | None: ...


class _Cancelled(Exception):
    pass


class Dialer:
    def __init__(
        self,
        dial_once: Callable[[], Awaitable[None]],
        post: PostStatus,
        *,
        attempts: int,
        retry_secs: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._dial_once = dial_once
        self._post = post
        self._attempts = attempts
        self._retry_secs = retry_secs
        self._sleep = sleep
        self._stop = asyncio.Event()
        self._attempt = 0
        self._ring_posted = True  # nothing rings before the first dialling
        self._ring_post: asyncio.Task | None = None

    def cancel(self) -> None:
        """Stop now: hang up what is ringing and dial nothing more."""
        self._stop.set()

    def ringing(self) -> None:
        """The phone of the current attempt rings."""
        if not self._ring_posted:
            self._ring_posted = True
            self._ring_post = asyncio.ensure_future(self._post_ringing())

    async def _post_ringing(self) -> None:
        if await self._post("ringing", attempt=self._attempt) == 409:
            self.cancel()

    async def run(self) -> str:
        """The call's result: answered, or the last attempt's result, or cancelled. The final result is posted
        (``answered``, or ``finished``), except a cancelled one: the web app knows that first."""
        try:
            for self._attempt in range(1, self._attempts + 1):
                if not await self._may_dial():
                    return FAULT
                result, detail = await self._one_attempt()
                if result == ANSWERED:
                    await self._tell(ANSWERED)
                    return ANSWERED
                logger.info(f"Phone call attempt {self._attempt}: {result} ({detail})")
                if not retried(result) or self._attempt == self._attempts:
                    await self._tell("finished", result, detail)
                    return result
                await self._tell("waiting_retry", result, detail)
                await self._unless_cancelled(self._sleep(self._retry_secs))
        except _Cancelled:
            logger.info("Phone call cancelled")
            return CANCELLED
        raise AssertionError("at least one attempt is made")

    async def _may_dial(self) -> bool:
        for number in range(DIALLING_TRIES):
            if number:
                await self._unless_cancelled(self._sleep(ASK_AGAIN_SECS))
            if await self._tell("dialling") == 200:
                return True
        logger.error("The web app does not take the call's status; nothing is dialled")
        return False

    async def _one_attempt(self) -> tuple[str, str]:
        self._ring_posted = False
        try:
            await self._unless_cancelled(self._dial_once())
            return ANSWERED, ""
        except _Cancelled:
            raise
        except Exception as exc:
            return result_of(exc), failure_detail(exc)
        finally:
            self._ring_posted = True
            if self._ring_post is not None:  # the web app hears "ringing" before what comes next
                await asyncio.gather(self._ring_post, return_exceptions=True)
                self._ring_post = None

    async def _tell(self, status: str, result: str = "", detail: str = "") -> int | None:
        answer = await self._unless_cancelled(
            self._post(status, attempt=self._attempt, result=result, detail=detail))
        if answer == 409:
            raise _Cancelled
        return answer

    async def _unless_cancelled(self, work: Awaitable[Any]) -> Any:
        """The result of ``work``; _Cancelled, with the work stopped, when the call is cancelled first."""
        task = asyncio.ensure_future(work)
        stop = asyncio.ensure_future(self._stop.wait())
        try:
            await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
            if self._stop.is_set():
                raise _Cancelled
            return task.result()
        finally:
            for unfinished in (task, stop):
                unfinished.cancel()
            await asyncio.gather(task, stop, return_exceptions=True)
