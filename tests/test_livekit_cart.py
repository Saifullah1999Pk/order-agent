"""The talk-to-order connector on LiveKit (spec 015 T009, research R1, FR-015): the agent asks the caller's page to add
the order by RPC; the page's answer is added or failed, and no answer (a timeout, an error, a page that left) is
unknown, never added."""

import asyncio
import json

from order_agent.heads.livekit.cart import ADD_TO_CART, CALLER_PREFIX, RpcCart, connector_view
from order_agent.jobs.capabilities.base import ConfirmedOrder, OrderLine

ORDER = ConfirmedOrder("o-1", (OrderLine("chicken-tikka", "medium", 3),))


class Participant:
    def __init__(self, answer=None, error=None, delay=0.0):
        self.answer, self.error, self.delay = answer, error, delay
        self.calls = []

    async def perform_rpc(self, **kwargs):
        self.calls.append(kwargs)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.answer


class Room:
    def __init__(self, participant):
        self.local_participant = participant


def submit(participant, timeout=10.0):
    return asyncio.run(RpcCart(Room(participant), "caller-abc", timeout=timeout).submit(ORDER))


def test_the_page_is_asked_with_the_order_and_its_added_answer_counts():
    page = Participant(answer='{"status": "added"}')
    result = submit(page)
    assert result.status == "added"
    (call,) = page.calls
    assert call["destination_identity"] == "caller-abc" and call["method"] == ADD_TO_CART == "order-agent.add_to_cart"
    assert json.loads(call["payload"]) == ORDER.payload() and call["response_timeout"] == 10.0


def test_a_failed_answer_keeps_its_reason():
    result = submit(Participant(answer='{"status": "failed", "reason": "Item unavailable"}'))
    assert (result.status, result.reason) == ("failed", "Item unavailable")


def test_an_error_or_a_page_that_left_is_unknown():
    result = submit(Participant(error=RuntimeError("Response timeout")))
    assert result.status == "unknown" and "Response timeout" in result.reason


def test_an_answer_that_is_not_understood_is_unknown():
    assert submit(Participant(answer="yes")).status == "unknown"


def test_only_a_talk_to_order_call_gets_a_connector():
    room = Room(Participant())
    view = connector_view("talk_to_order", room, "abc")
    assert isinstance(view["connector"], RpcCart) and view["connector"].caller == CALLER_PREFIX + "abc"
    assert view["connector"]._timeout == 30.0  # an outer bound: the package's cart_answer_seconds decides
    assert connector_view("restaurant_order", room, "abc") is None
    assert connector_view("help_line", room, "abc") is None
