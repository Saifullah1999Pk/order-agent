"""Spec 004 T2: with listening on, OrderSession refuses a price, non-zero fee/tax or total the restaurant has not said."""

from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal


@pytest.fixture
def s(brief):
    return OrderSession(brief, NOW, listen=True)


def test_unheard_price_refused(s):
    r = s.add_item("chicken biryani", 2, D("1375"))
    assert not r.ok
    assert "the restaurant has not said 1375" in r.message
    assert "Ask them to repeat" in r.message
    assert s.items == []


def test_unheard_set_price_refused(s):
    assert s.add_item("chicken biryani", 2).ok
    r = s.set_price("chicken biryani", D("1175"))
    assert not r.ok
    assert "the restaurant has not said 1175" in r.message


def test_unheard_fee_refused(s):
    assert not s.set_fees(D("200"), None).ok
    s.hear("No delivery fee and no tax.")  # zero must now be said as none (spec 005 follow-up, run 20261130-121742)
    assert s.set_fees(D("0"), D("0")).ok


def test_unheard_total_refused(make_brief):
    s = OrderSession(make_brief(budget_pkr=D("3000")), NOW, listen=True)
    s.hear("The total for two chicken biryani and one raita is Rs 2700, including delivery.")
    assert s.add_item("chicken biryani", 2).ok
    assert s.add_item("raita", 1).ok
    s.hear("No delivery fee, no tax, no minimum order. Delivery takes 45 minutes.")  # zero must be said as none
    s.set_fees(D("0"), D("0")); s.set_minimum_order(D("0"))  # spec 005: fee, tax, minimum known first
    s.agent_said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")  # spec 006: the agent gave its address and number
    r = s.confirm_order(D("2300"), 45)
    assert not r.ok and "has not said 2300" in r.message
    assert s.confirm_order(D("2700"), 45).ok


def test_heard_values_accepted(s):
    s.hear("biryani is Rs 1,150 each, raita Rs 250, delivery fee Rs 150, no tax")
    assert s.add_item("chicken biryani", 2, D("1150")).ok
    assert s.add_item("raita", 1, D("250")).ok is False  # 2300 + 250 > 2500: refused for budget, not grounding
    assert "has not said" not in s.events[-1].message
    assert s.set_fees(D("150"), D("0")).ok


def test_heard_written_differently(s):
    s.hear("That comes to two thousand five hundred.")
    assert s.add_item("chicken biryani", 2).ok
    s.hear("No delivery fee, no tax, no minimum order. Delivery takes 45 minutes.")  # zero must be said as none
    s.set_fees(D("0"), D("0")); s.set_minimum_order(D("0"))  # spec 005: fee, tax, minimum known first
    s.agent_said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")  # spec 006: the agent gave its address and number
    assert s.confirm_order(D("2500.00"), 45, [("chicken biryani", 2)]).ok


def test_heard_earlier_still_counts(s):
    s.hear("biryani Rs 1150")
    for line in ("Sure.", "Anything else?", "No tax and no minimum order."):
        s.hear(line)
    assert s.add_item("chicken biryani", 1, D("1150")).ok


def test_correction_flag_does_not_bypass(s):
    r = s.add_item("chicken biryani", 1, D("1000"), price_corrected=True)
    assert not r.ok and "has not said 1000" in r.message
    assert not s.set_fees(D("120"), None, corrected=True).ok


def test_listening_off_by_default(brief):
    s = OrderSession(brief, NOW)
    assert not s.listening
    assert s.add_item("chicken biryani", 2, D("1100")).ok


def test_listening_property(s):
    assert s.listening


# Replays of runs where the bot invented numbers (spec "Evidence").


def test_replay_162239_total_2300(s):
    s.hear("We have chicken biryani available at Rs 1150 each and raita at Rs 250. Your total will be Rs 2700, including delivery which takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("1150")).ok
    r = s.confirm_order(D("2300"), 45, [("chicken biryani", 2)])
    assert not r.ok and "has not said 2300" in r.message
    assert s.state == "open"


def test_replay_181447_price_1175_total_2500(s):
    s.hear("We have two chicken biryanis and one raita available. The total for your order will be Rs 2900, including delivery.")
    s.hear("The delivery fee is Rs 150, and there is no minimum order. The total of Rs 2900 includes the delivery fee and the price of two chicken biryanis (Rs 2600) plus one raita (Rs 150). Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2).ok
    r = s.set_price("chicken biryani", D("1175"))
    assert not r.ok and "has not said 1175" in r.message
    r = s.confirm_order(D("2500"), 45, [("chicken biryani", 2)])
    assert not r.ok and "has not said 2500" in r.message


def test_replay_155954_price_1375(s):
    s.hear("The price for two chicken biryani is Rs 2750, and one raita is Rs 150.")
    r = s.add_item("chicken biryani", 2, D("1375"))
    assert not r.ok
    assert "has not said 1375" in r.message  # not a budget reason
