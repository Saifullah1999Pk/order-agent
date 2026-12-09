"""One call at a time: Whisper and Kokoro share the server's CPUs and every call shares the Gemini free tier.

A plain ASGI middleware (no FastAPI/Starlette import, per the voice head's import rules) answers POST /start
with 409 while a call runs; run_bot also takes the slot itself (two /start requests can race past the
middleware before either bot starts) and releases it in every ending through run_in_slot.
"""

import json
from collections.abc import Awaitable, Callable

from loguru import logger

BUSY_TEXT = "Someone is on a call right now, try again in a minute"


class CallSlot:
    """The single call slot. Event-loop code only (no locking needed: no await between check and set)."""

    def __init__(self) -> None:
        self._busy = False

    @property
    def busy(self) -> bool:
        return self._busy

    def try_acquire(self) -> bool:
        if self._busy:
            return False
        self._busy = True
        return True

    def release(self) -> None:
        self._busy = False


CALL_SLOT = CallSlot()


async def run_in_slot(slot: CallSlot, call: Callable[[], Awaitable[object]]) -> bool:
    """Run one call holding the slot; False (call not run) when another call holds it.

    The slot is released however the call ends: normal end, idle timeout, client hang-up or an exception
    (which still propagates)."""
    if not slot.try_acquire():
        logger.warning("A call is already running; this one is not started")
        return False
    try:
        await call()
    finally:
        slot.release()
    return True


class BusyStartMiddleware:
    """ASGI middleware: POST /start gets 409 {"error": "busy", "message": BUSY_TEXT} while the slot is busy."""

    def __init__(self, app, slot: CallSlot = CALL_SLOT) -> None:
        self.app = app
        self.slot = slot

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] == "http"
            and scope.get("method") == "POST"
            and scope.get("path", "").rstrip("/") == "/start"
            and self.slot.busy
        ):
            body = json.dumps({"error": "busy", "message": BUSY_TEXT}).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 409,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def register_call_slot(app, slot: CallSlot = CALL_SLOT) -> None:
    """Add the busy answer to a FastAPI app (the Pipecat runner's), once; call before the server starts."""
    if any(getattr(m, "cls", None) is BusyStartMiddleware for m in app.user_middleware):
        return
    app.add_middleware(BusyStartMiddleware, slot=slot)
