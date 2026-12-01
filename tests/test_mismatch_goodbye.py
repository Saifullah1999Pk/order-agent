"""A total that still does not match after the restaurant itemised: give up politely, in exact words, and code ends the call.

Why: audio run 20261130-140214 (happy_path). The simulator quoted Rs 2250 for an order whose stated prices and fee
add up to Rs 2100. confirm_order rightly refused, the bot asked for an itemised bill again and again, and the call
ran to max duration (call_dropped). The first mismatch still asks the restaurant to itemise; only when the restaurant
has spoken since and the total still does not match does the refusal give the exact goodbye.
"""

import asyncio
import json
from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.controller import CallController
from order_agent.controller.speech import SpokenTextGuard
from order_agent.model.rules import MISMATCH_GOODBYE, OVER_BUDGET_GOODBYE, OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal
SAID = "Biryani Rs 900 each, raita Rs 150, delivery fee Rs 150, no tax, no minimum order. Delivery takes 45 minutes."
DETAILS = "Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000."


def _ready(s):
    s.hear(SAID)
    s.hear("The total is Rs 2250.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.add_item("raita", 1, D("150")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said(DETAILS)


@pytest.fixture
def s(brief):
    s = OrderSession(brief, NOW, listen=True)
    _ready(s)
    return s


def test_first_mismatch_still_asks_to_itemise(s):
    r = s.confirm_order(D("2250"), 45)
    assert not r.ok
    assert "itemise" in r.message
    assert MISMATCH_GOODBYE not in r.message


def test_second_mismatch_in_the_same_turn_still_asks_to_itemise(s):
    s.confirm_order(D("2250"), 45)
    r = s.confirm_order(D("2250"), 45)  # the restaurant has not spoken since: no new information
    assert MISMATCH_GOODBYE not in r.message


def test_mismatch_after_the_restaurant_itemised_gives_the_exact_goodbye(s):
    s.confirm_order(D("2250"), 45)  # Rs 150 over: first the fee-twice / quantity hint (spec 008 FR-001)
    s.hear("Okay, Rs 2250.")
    assert "itemise" in s.confirm_order(D("2250"), 45).message  # then "itemise"
    s.hear("The total is Rs 2250, which includes Rs 1800 for two chicken biryani, Rs 150 for one raita and Rs 150 for delivery.")
    r = s.confirm_order(D("2250"), 45)
    assert not r.ok
    assert f'say exactly "{MISMATCH_GOODBYE}" and call end_call with outcome not_ordered' in r.message
    assert s.state == "open"


def test_matching_total_after_itemising_confirms(s):
    s.confirm_order(D("2250"), 45)
    s.hear("Sorry, my mistake: the total is Rs 2100.")
    assert s.confirm_order(D("2100"), 45).ok


def test_goodbye_lines_are_distinct_and_speakable():
    from order_agent.controller.speech import looks_like_code

    assert MISMATCH_GOODBYE != OVER_BUDGET_GOODBYE
    assert "total" in MISMATCH_GOODBYE and "budget" not in MISMATCH_GOODBYE
    assert not looks_like_code(MISMATCH_GOODBYE)


def _say(guard, text):
    return asyncio.run(guard(text, "sentence"))


def _sentences(line):
    import re

    return re.findall(r"[^.!?]+[.!?]", line)


def test_guard_reports_the_mismatch_goodbye_once_and_drops_repeats():
    calls = []
    guard = SpokenTextGuard(on_mismatch_goodbye=lambda: calls.append("mismatch"), on_goodbye=lambda: calls.append("budget"))
    first, second = (x.strip() for x in _sentences(MISMATCH_GOODBYE))
    assert _say(guard, first) == first
    assert calls == []
    assert _say(guard, second) == second
    assert calls == ["mismatch"]
    assert _say(guard, first).strip() == ""  # a repeat is not spoken
    assert calls == ["mismatch"]


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


class FakeHooks:
    def __init__(self):
        self.log = []

    async def inject(self, text):
        self.log.append(("inject", text))

    async def hangup(self):
        self.log.append(("hangup",))


async def test_controller_ends_the_call_as_not_ordered(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    hooks = FakeHooks()
    c.attach_hooks(hooks)
    c.mismatch_goodbye_said()
    await _settle()
    data = json.loads(c.report_path.read_text(encoding="utf-8"))
    assert data["outcome"] == "not_ordered"
    assert "total did not match" in data["reason"]
    assert hooks.log == [("hangup",)]


def test_pipeline_wires_the_mismatch_goodbye():
    import inspect

    from order_agent.heads.voice import pipeline

    assert "on_mismatch_goodbye=controller.mismatch_goodbye_said" in inspect.getsource(pipeline.run_bot)
