"""One call at a time: Whisper and Kokoro share the server's CPUs and every call shares the Gemini free tier.

A plain ASGI middleware (no FastAPI/Starlette import, per the shared heads' import rules) guards POST /start:
409 while a call runs, and 400 when the page's call request (the body's restaurant_id and goal) is not valid,
so no bot starts for it. run_bot also takes the slot itself (two /start requests can race past the middleware
before either bot starts) and releases it in every ending through run_in_slot; brief_for_call re-checks the
request on the bot side.
"""

import json
from collections.abc import Awaitable, Callable
from pathlib import Path

from loguru import logger

from order_agent.heads.shared.call_request import karachi_now, menu_request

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


async def _send_json(send, status: int, data: dict) -> None:
    body = json.dumps(data).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


MAX_START_BODY = 16 * 1024  # a call request is a restaurant id and a short goal; nothing near this


async def _read_body(receive) -> bytes | None:
    """The request body; None once it passes MAX_START_BODY (read no further)."""
    chunks, size = [], 0
    while True:
        message = await receive()
        if message["type"] != "http.request":  # the client went away
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > MAX_START_BODY:
            return None
        chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


def _call_request(raw: bytes):
    """The /start request's "body" field (the page's call request); None when absent or not JSON (the runner
    then treats the request as empty, as before)."""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return None
    return data.get("body") if isinstance(data, dict) else None


class BusyStartMiddleware:
    """ASGI middleware on POST /start: 409 {"error": "busy", "message": BUSY_TEXT} while the slot is busy;
    400 {"error": "bad_request", "message": <plain text>} when the call request is not valid (menu_request's
    rules); 413 {"error": "bad_request", "message": "Request too large."} past MAX_START_BODY; anything else
    passes through with its body intact. A request without a call request (the
    developer client at /client/) always passes."""

    def __init__(self, app, slot: CallSlot = CALL_SLOT, restaurants_dir: Path = Path("restaurants"), clock=karachi_now) -> None:
        self.app = app
        self.slot = slot
        self.restaurants_dir = restaurants_dir
        self.clock = clock  # Karachi time: a deliver_by the restaurant cannot meet is refused here

    async def __call__(self, scope, receive, send) -> None:
        if not (
            scope["type"] == "http"
            and scope.get("method") == "POST"
            and scope.get("path", "").rstrip("/") == "/start"
        ):
            await self.app(scope, receive, send)
            return
        if self.slot.busy:
            await _send_json(send, 409, {"error": "busy", "message": BUSY_TEXT})
            return
        raw = await _read_body(receive)
        if raw is None:
            await _send_json(send, 413, {"error": "bad_request", "message": "Request too large."})
            return
        try:
            menu_request(_call_request(raw), self.restaurants_dir, now=self.clock())
        except ValueError as exc:
            logger.warning(f"Call request refused: {exc}")
            await _send_json(send, 400, {"error": "bad_request", "message": str(exc)})
            return

        replayed = False

        async def replay():
            # The body was read here; hand it on once, then let the app see later messages (a disconnect).
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def register_call_slot(app, slot: CallSlot = CALL_SLOT, restaurants_dir: Path = Path("restaurants"), clock=karachi_now) -> None:
    """Add the /start guard to a FastAPI app (the Pipecat runner's), once; call before the server starts."""
    if any(getattr(m, "cls", None) is BusyStartMiddleware for m in app.user_middleware):
        return
    app.add_middleware(BusyStartMiddleware, slot=slot, restaurants_dir=restaurants_dir, clock=clock)
