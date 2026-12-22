"""Spec 003 H2: once the agent has said the exact over-budget goodbye, code ends the call as not_ordered.

Why: the LLM often never called end_call after the goodbye. The restaurant's replies plus empty-turn nudges
re-ran it, it said the goodbye again (6x in 20261129-160739), and the call ran to max turns: call_dropped.
"""

import asyncio
import inspect
import json
from datetime import datetime
from decimal import Decimal

from order_agent.jobs.restaurant_order.call import CallController
from order_agent.jobs.restaurant_order.lines import SpokenTextGuard
from order_agent.model.rules import OVER_BUDGET_GOODBYE

NOW = datetime(2026, 11, 23, 19, 30)
FIRST, SECOND = "I'm sorry, that is over my budget, so I won't order today.", "Thank you, goodbye."


class FakeHooks:
    def __init__(self):
        self.log = []

    async def inject(self, text):
        self.log.append(("inject", text))

    async def hangup(self):
        self.log.append(("hangup",))


def _controller(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    hooks = FakeHooks()
    c.attach_hooks(hooks)
    return c, hooks


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_goodbye_ends_the_call_as_not_ordered(brief, tmp_path):
    c, hooks = _controller(brief, tmp_path)
    c.over_budget_goodbye_said()
    await _settle()
    assert c.finished
    data = json.loads(c.report_path.read_text(encoding="utf-8"))
    assert data["outcome"] == "not_ordered"
    assert "over budget" in data["reason"]
    assert hooks.log == [("hangup",)]


async def test_goodbye_after_a_confirmed_order_does_not_end_it(brief, tmp_path):
    c, hooks = _controller(brief, tmp_path)
    c.session.hear("Biryani Rs 900, delivery Rs 150, no tax, no minimum, total Rs 1950. Delivery takes 45 minutes.")
    assert c.session.add_item("chicken biryani", 2, Decimal("900")).ok
    assert c.session.set_fees(Decimal("150"), Decimal("0")).ok
    assert c.session.set_minimum_order(Decimal("0")).ok
    c.session.agent_said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")  # spec 006: the agent gave its address and number
    assert c.session.confirm_order(Decimal("1950"), 45).ok
    c.over_budget_goodbye_said()
    await _settle()
    assert not c.finished and hooks.log == []


async def test_goodbye_after_the_call_ended_is_ignored(brief, tmp_path):
    c, hooks = _controller(brief, tmp_path)
    await c.finish("not_ordered", "ended by end_call")
    c.over_budget_goodbye_said()
    await _settle()
    assert hooks.log == []


def _say(guard, text):
    return asyncio.run(guard(text, "sentence"))


def test_guard_reports_the_goodbye_once_after_the_whole_line():
    calls = []
    guard = SpokenTextGuard(on_goodbye=lambda: calls.append("goodbye"))
    assert f"{FIRST} {SECOND}" == OVER_BUDGET_GOODBYE
    _say(guard, FIRST)
    assert calls == []  # not before the line is complete
    _say(guard, SECOND)
    assert calls == ["goodbye"]
    _say(guard, FIRST)
    _say(guard, SECOND)
    assert calls == ["goodbye"]  # once per call


def test_guard_ignores_other_goodbyes():
    calls = []
    guard = SpokenTextGuard(on_goodbye=lambda: calls.append("goodbye"))
    _say(guard, "Thank you, goodbye.")  # e.g. after a confirmed order
    assert calls == []


def test_pipeline_wires_the_goodbye_to_the_controller():
    from order_agent.heads.voice import pipeline

    src = inspect.getsource(pipeline.run_call)
    assert "SpokenTextGuard(on_goodbye=controller.over_budget_goodbye_said, on_spoken=controller.agent_spoke, on_mismatch_goodbye=controller.mismatch_goodbye_said, on_order_goodbye=controller.order_goodbye_said, rewrite=controller.after_acknowledgement, on_no_prices_goodbye=controller.no_prices_goodbye_said, spoken_text=controller.job.spoken_text)" in src  # spec 006 on_spoken; mismatch goodbye
