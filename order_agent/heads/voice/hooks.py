"""The voice head's CallHooks: the two things only the Pipecat pipeline can do; and the call result for the page."""

from collections.abc import Awaitable, Callable
from decimal import Decimal

from loguru import logger
from pipecat.frames.frames import EndWorkerFrame, LLMRunFrame

from order_agent.model.report import CallReport


class PipecatHooks:
    def __init__(self, context, worker, llm, before_hangup: Callable[[], Awaitable[object]] | None = None) -> None:
        self._context = context
        self._worker = worker
        self._llm = llm
        self._before_hangup = before_hangup

    async def inject(self, text: str) -> None:
        self._context.add_message({"role": "developer", "content": text})
        await self._worker.queue_frames([LLMRunFrame()])

    async def hangup(self) -> None:
        if self._before_hangup is not None:  # the call result goes to the page while it is still connected
            try:
                await self._before_hangup()
            except Exception:
                logger.exception("Before-hangup step failed; hanging up anyway")
        # Pushed downstream from the LLM, so the frames queued ahead (the goodbye) are flushed first.
        await self._llm.push_frame(EndWorkerFrame())


def _money(value) -> str | None:
    if value is None:
        return None
    return f"{value:f}" if isinstance(value, Decimal) else str(value)


def call_result_message(report: CallReport) -> dict:
    """The page's result card: {"type": "call_result", ...}, amounts as strings, delivery time as HH:MM.

    total_pkr is the total the restaurant confirmed, else the cart's own total, else None (unknown)."""
    total = report.quoted_total_pkr if report.quoted_total_pkr is not None else report.cart_total_pkr
    return {
        "type": "call_result",
        "outcome": report.outcome,
        "reason": report.reason,
        "items": [
            {"name": item["name"], "quantity": item["quantity"], "unit_price_pkr": _money(item.get("unit_price_pkr"))}
            for item in report.items
        ],
        "total_pkr": _money(total),
        "delivery_eta": report.delivery_eta.strftime("%H:%M") if report.delivery_eta else None,
    }


class CallResultSender:
    """Sends the call_result message to the page at most once, only while the client is connected.

    send_message is an RTVI server-message sender (worker.rtvi.send_server_message); report gives the
    controller's report (None until the call is finished). send() never raises."""

    def __init__(self, send_message: Callable[[dict], Awaitable[object]], report: Callable[[], CallReport | None]) -> None:
        self._send_message = send_message
        self._report = report
        self.connected = False
        self.sent = False

    def watch(self, transport) -> None:
        """Follow the transport's connection (alongside the bridge's own handlers for the same events)."""

        @transport.event_handler("on_client_connected")
        async def _connected(transport, client):
            self.connected = True

        @transport.event_handler("on_client_disconnected")
        async def _disconnected(transport, client):
            self.connected = False

    async def send(self) -> bool:
        if self.sent or not self.connected:
            return False
        try:
            report = self._report()
            if report is None:
                return False
            await self._send_message(call_result_message(report))
        except Exception:
            logger.exception("Could not send the call result to the page")
            return False
        self.sent = True
        return True
