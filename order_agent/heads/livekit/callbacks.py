"""The LiveKit agent tells the web app when a call starts and ends, so the one-call slot stays correct across both
stacks (spec 011 Decision 3, research R9, contracts/agent-callbacks.md).

Both processes run on one machine: the agent posts straight to the app (ORDER_AGENT_WEB_URL, not through the proxy)
with the shared secret ORDER_AGENT_INTERNAL_TOKEN in the X-Order-Agent-Token header. Each request has 3 s. A
call-start is tried once (the agent rejects the job unless the app answers 200); a call-end is retried 3 times,
since a lost one would keep the slot until the app's safety check, but not after a 403 (a refused token stays
refused). The token is never logged.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import aiohttp
from loguru import logger

from order_agent.config import Settings

CALL_START_PATH = "/internal/livekit/call-start"
CALL_END_PATH = "/internal/livekit/call-end"
PHONE_STATUS_PATH = "/internal/livekit/phone-status"
PHONE_IN_PATH = "/internal/livekit/phone-in"
TOKEN_HEADER = "X-Order-Agent-Token"
TIMEOUT_SECS = 3.0
CALL_END_RETRIES = 3
RETRY_DELAY_SECS = 0.5  # doubled after each failed try

# (url, headers, json body, timeout secs) -> HTTP status; raises when the app cannot be reached.
Post = Callable[[str, dict, dict, float], Awaitable[int]]


async def aiohttp_post(url: str, headers: dict, body: dict, timeout: float) -> int:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        async with session.post(url, json=body, headers=headers) as response:
            await response.read()
            return response.status


class WebAppCallbacks:
    def __init__(
        self,
        base_url: str,
        token: str | None,
        *,
        post: Post = aiohttp_post,
        timeout: float = TIMEOUT_SECS,
        retries: int = CALL_END_RETRIES,
        retry_delay: float = RETRY_DELAY_SECS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._post = post
        self._timeout = timeout
        self._retries = retries
        self._retry_delay = retry_delay
        self._sleep = sleep

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs) -> WebAppCallbacks:
        return cls(settings.web_url, settings.internal_token, **kwargs)

    def __repr__(self) -> str:
        return f"WebAppCallbacks({self.base_url!r})"

    async def call_start(self, call_id: str, room: str, job_id: str) -> bool:
        """True only when the app answers 200 (this call holds the slot); the agent then accepts the job."""
        return await self.call_start_status(call_id, room, job_id) == 200

    async def call_start_status(self, call_id: str, room: str, job_id: str) -> int | None:
        """The app's answer to call-start: 200 (this call holds the slot), 409 (another call does), another status,
        or None when it did not answer in time or could not be reached (the app may still have made it active)."""
        status = await self._send(CALL_START_PATH, {"call_id": call_id, "room": room, "job_id": job_id})
        if status != 200:
            logger.warning(f"Call start refused by the web app (status {status}); the job is rejected")
        return status

    async def phone_in(self, room: str, job_id: str, choice_id: str) -> int | None:
        """A customer's call rings in this room (spec 012): 200, it has the slot; 409, another call does, so they must
        hear busy; None: the app did not answer (it may still have given us the slot)."""
        return await self._send(PHONE_IN_PATH, {"room": room, "job_id": job_id, "choice_id": choice_id})

    async def phone_status(self, call_id: str, room: str, status: str, *, attempt: int = 0, result: str = "",
                           detail: str = "") -> int | None:
        """One step of a phone call (spec 012), posted once. 409: not the current call any more, so dial nothing; None:
        the app did not answer."""
        return await self._send(PHONE_STATUS_PATH, {"call_id": call_id, "room": room, "status": status,
                                                    "attempt": str(attempt), "result": result, "detail": detail})

    async def call_end(self, call_id: str, room: str, outcome: str, report: str) -> bool:
        """Tells the app the call is over (it frees the slot); False if every try failed."""
        body = {"call_id": call_id, "room": room, "outcome": outcome, "report": report}
        delay = self._retry_delay
        for attempt in range(1 + self._retries):
            if attempt:
                await self._sleep(delay)
                delay *= 2
            status = await self._send(CALL_END_PATH, body)
            if status == 200:
                return True
            if status == 403:
                logger.error("The web app refused the call end (403: check ORDER_AGENT_INTERNAL_TOKEN); not retried")
                return False
        logger.error(f"The web app did not take the call end after {1 + self._retries} tries; "
                     "its safety check will free the slot")
        return False

    async def _send(self, path: str, body: dict) -> int | None:
        if not self._token:
            logger.error("ORDER_AGENT_INTERNAL_TOKEN is not set; the web app cannot be told about calls")
            return None
        try:
            return await asyncio.wait_for(
                self._post(self.base_url + path, {TOKEN_HEADER: self._token}, body, self._timeout), self._timeout
            )
        except Exception as exc:  # unreachable, timed out, refused
            logger.warning(f"Web app callback {path} failed: {type(exc).__name__}")
            return None
