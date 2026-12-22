"""Spec 009: say yes and goodbye before hanging up on a confirmed order.

Why: mining the saved calls since 2026-11-28, 69 of 80 ordered calls ended on the restaurant's line. In 31 of
them the restaurant had just asked "Would you like to place the order?": the bot hung up without a yes.
"""

import asyncio
import inspect
import json
from datetime import datetime
from decimal import Decimal

from order_agent.jobs.restaurant_order.call import CallController
from order_agent.jobs.restaurant_order.lines import SpokenTextGuard
from order_agent.model.rules import ORDER_GOODBYE, OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal
FIRST, SECOND = "Yes, please go ahead with the order.", "Thank you, goodbye."


def _confirmed(s):
    s.hear("Biryani Rs 900 each, delivery Rs 150, no tax, no minimum order, total Rs 1950. Would you like to place the order? Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")
    r = s.confirm_order(D("1950"), 45)
    assert r.ok
    return r


def test_the_line_is_the_two_sentences():
    assert f"{FIRST} {SECOND}" == ORDER_GOODBYE


def test_a_confirmed_order_gives_the_exact_closing_line(brief):
    r = _confirmed(OrderSession(brief, NOW, listen=True))
    assert f'say exactly "{ORDER_GOODBYE}"' in r.message
    assert 'then call end_call with outcome "ordered"' in r.message


def test_hanging_up_silently_after_confirming_is_refused_once(brief):
    s = OrderSession(brief, NOW, listen=True)
    _confirmed(s)
    r = s.end("ordered", "done")
    assert not r.ok and ORDER_GOODBYE in r.message
    assert s.end("ordered", "done").ok  # never a dropped order


def test_hanging_up_after_saying_something_is_allowed(brief):
    s = OrderSession(brief, NOW, listen=True)
    _confirmed(s)
    s.agent_said("Great, thank you so much, goodbye.")
    assert s.end("ordered", "done").ok


def test_without_listening_hanging_up_is_allowed(brief):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.confirm_order(D("1950"), 45).ok
    assert s.end("ordered", "done").ok


# -- the speech filter and the controller ---------------------------------------------------------


class FakeHooks:
    def __init__(self):
        self.log = []

    async def inject(self, text):
        self.log.append(("inject", text))

    async def hangup(self):
        self.log.append(("hangup",))


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def _say(guard, text):
    return asyncio.run(guard(text, "sentence"))


def test_guard_reports_the_closing_line_once_after_the_whole_line():
    calls = []
    guard = SpokenTextGuard(on_order_goodbye=lambda: calls.append("order"))
    _say(guard, FIRST)
    assert calls == []
    _say(guard, SECOND)
    assert calls == ["order"]
    assert _say(guard, FIRST) == ""  # a repeat is not spoken again
    assert calls == ["order"]


def test_guard_does_not_mix_up_the_closing_line_with_the_over_budget_goodbye():
    calls = []
    guard = SpokenTextGuard(on_goodbye=lambda: calls.append("over budget"), on_order_goodbye=lambda: calls.append("order"))
    _say(guard, "I'm sorry, that is over my budget, so I won't order today.")
    _say(guard, SECOND)
    assert calls == ["over budget"]


async def test_the_closing_line_ends_a_confirmed_call_as_ordered(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    hooks = FakeHooks()
    c.attach_hooks(hooks)
    _confirmed(c.session)
    c.order_goodbye_said()
    await _settle()
    assert c.finished
    data = json.loads(c.report_path.read_text(encoding="utf-8"))
    assert data["outcome"] == "ordered" and data["quoted_total_pkr"] == "1950"
    assert hooks.log == [("hangup",)]


async def test_the_closing_line_before_confirming_does_not_end_the_call(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    hooks = FakeHooks()
    c.attach_hooks(hooks)
    c.order_goodbye_said()
    await _settle()
    assert not c.finished and hooks.log == []


def test_pipeline_wires_the_closing_line_to_the_controller():
    from order_agent.heads.voice import pipeline

    assert "on_order_goodbye=controller.order_goodbye_said" in inspect.getsource(pipeline.run_call)


async def test_the_closing_line_and_end_call_together_write_one_ordered_report(brief, tmp_path):
    """Pre-mortem (2026-12-01): the bot says the line and calls end_call in the same response. Both end paths run;
    there must be one report, outcome ordered, and nothing may raise."""
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    hooks = FakeHooks()
    c.attach_hooks(hooks)
    _confirmed(c.session)
    c.agent_spoke(ORDER_GOODBYE)  # the speech filter reports the spoken sentence...
    c.order_goodbye_said()  # ...and the whole closing line
    outcome = await c.perform("end_call", {"outcome": "ordered", "reason": "order placed"})
    await _settle()
    assert outcome.ok
    assert len(list(tmp_path.rglob("*.json"))) == 1
    data = json.loads(c.report_path.read_text(encoding="utf-8"))
    assert data["outcome"] == "ordered"
    assert hooks.log.count(("hangup",)) >= 1


async def test_end_call_first_then_the_closing_line_is_harmless(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    hooks = FakeHooks()
    c.attach_hooks(hooks)
    _confirmed(c.session)
    c.agent_spoke("Thank you so much.")
    assert (await c.perform("end_call", {"outcome": "ordered", "reason": "order placed"})).ok
    assert c.order_goodbye_said() is False  # already finished: ignored
    await _settle()
    assert len(list(tmp_path.rglob("*.json"))) == 1
