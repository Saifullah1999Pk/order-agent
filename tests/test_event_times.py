"""Tool events carry the time they happened (scored run 11, 20261205-223510).

Every tool event of a saved call had the call's start time, so a reader could not tell whether the bot
recorded the fee before or after a line it said. The model keeps its fixed clock for the rules (the
delivery deadline); the controller stamps each event with the real time, like transcript lines.
"""

import asyncio
from datetime import datetime
from decimal import Decimal as D

from order_agent.jobs.restaurant_order.call import CallController
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)


def test_a_session_without_a_clock_stamps_events_with_its_fixed_time(brief):
    s = OrderSession(brief, NOW)
    s.set_fees(D("150"), D("0"))
    assert s.events[-1].at == NOW


def test_a_session_stamps_each_event_with_its_clock(brief):
    times = iter([datetime(2026, 11, 23, 19, 31), datetime(2026, 11, 23, 19, 32)])
    s = OrderSession(brief, NOW, clock=lambda: next(times))
    s.set_fees(D("150"), D("0"))
    s.set_minimum_order(D("0"))
    assert [e.at for e in s.events] == [datetime(2026, 11, 23, 19, 31), datetime(2026, 11, 23, 19, 32)]
    assert s.now == NOW  # the rules still use the call's start time


def test_the_controller_stamps_tool_events_with_the_real_time(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    c.add_line("restaurant", "Delivery fee is 150, no tax.")
    before = datetime.now()
    asyncio.run(c.perform("set_fees", {"delivery_fee_pkr": "150", "tax_pkr": "0"}))
    assert before <= c.session.events[-1].at <= datetime.now()
