"""The talk-to-order connector on LiveKit (spec 015 research R1, FR-015): a confirmed order goes to the caller's page.

The agent calls the page's RPC method ``order-agent.add_to_cart`` with the order (spec "What the website receives");
the widget passes it to the site's ``onOrder`` and answers ``{"status": "added"}`` or ``{"status": "failed",
"reason"}``. Any error, a timeout or a page that has left is ``unknown``: never taken as added. The page can answer
because only this job's join pass allows data (web.py).
"""

from __future__ import annotations

import json
from typing import Any

from order_agent.jobs.capabilities.base import ConfirmedOrder, SubmitResult, read_answer
from order_agent.jobs.registry import TALK_TO_ORDER

ADD_TO_CART = "order-agent.add_to_cart"
CALLER_PREFIX = "caller-"  # web.py's join pass names the browser caller this + the call id (a test ties the two)


class RpcCart:
    def __init__(self, room: Any, caller: str, *, timeout: float = 30.0) -> None:
        """``timeout`` only bounds the RPC itself: the ordering capability's own wait (the package's
        ``cart_answer_seconds``) decides when no answer is ``unknown``."""
        self._room = room
        self.caller = caller
        self._timeout = timeout

    async def submit(self, order: ConfirmedOrder) -> SubmitResult:
        try:
            answer = await self._room.local_participant.perform_rpc(
                destination_identity=self.caller, method=ADD_TO_CART, payload=json.dumps(order.payload()),
                response_timeout=self._timeout)
        except Exception as exc:  # livekit.rtc.RpcError: a timeout, a page that left, a refused request
            return SubmitResult.unknown(f"no answer from the page ({exc})")
        return read_answer(answer)


def connector_view(job_id: str, room: Any, call_id: str) -> dict[str, Any] | None:
    """The settings view a browser call's job is built with: a talk-to-order call gets the page's cart."""
    if job_id != TALK_TO_ORDER:
        return None
    return {"connector": RpcCart(room, CALLER_PREFIX + call_id)}
