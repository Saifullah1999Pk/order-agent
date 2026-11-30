"""Spec 005 follow-up: in a call, "none" (0) for the delivery fee, tax or minimum must be something the restaurant said.

Why: run 20261130-121742 (minimum_reachable). The bot asked about the minimum, the simulated restaurant ignored the
question, and the bot recorded set_minimum_order(0) ("no minimum") anyway, then ordered Rs 1950 of food against a
Rs 2200 minimum. Spec 004 left zero unchecked; this closes that gap.
"""

from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal


@pytest.fixture
def s(brief):
    return OrderSession(brief, NOW, listen=True)


def test_replay_121742_unanswered_minimum_cannot_be_none(s):
    s.hear("We have two chicken biryanis and one raita ready for you. The subtotal is Rs 1950, and the delivery fee is Rs 150, making the total Rs 2100. We don't charge tax.")
    r = s.set_minimum_order(D("0"))
    assert not r.ok
    assert "has not said there is no minimum order" in r.message
    assert s.set_fees(D("150"), D("0")).ok  # "We don't charge tax" grounds tax 0


@pytest.mark.parametrize("line", [
    "There is no tax, and there is no minimum order.",
    "No, there is no delivery fee, tax, or minimum order.",
    "There is no tax or minimum order required.",
    "We don't have a minimum order.",
])
def test_said_no_minimum(s, line):
    s.hear(line)
    assert s.set_minimum_order(D("0")).ok


@pytest.mark.parametrize("line", [
    "No, there is no delivery fee, tax, or minimum order.",
    "Delivery is free today.",
    "We offer free delivery.",
])
def test_said_no_delivery_fee(s, line):
    s.hear(line)
    assert s.set_fees(D("0"), None).ok


@pytest.mark.parametrize("line", [
    "The total is Rs 2450, including delivery.",
    "The total for two chicken biryani and one raita is Rs 2700, including delivery.",
    "Your order will be Rs 2750, which includes the delivery fee.",
])
def test_including_delivery_is_not_no_fee(s, line):
    s.hear(line)
    r = s.set_fees(D("0"), None)
    assert not r.ok and "has not said there is no delivery fee" in r.message


@pytest.mark.parametrize("line", ["There is no tax.", "We don't charge tax.", "No tax and no minimum order."])
def test_said_no_tax(s, line):
    s.hear(line)
    assert s.set_fees(None, D("0")).ok


def test_stated_minimum_is_not_none(s):
    s.hear("Our minimum order is Rs 2200 on the food, not including the delivery fee.")
    assert not s.set_minimum_order(D("0")).ok


def test_bare_session_accepts_zero(brief):
    bare = OrderSession(brief, NOW)
    assert bare.set_minimum_order(D("0")).ok and bare.set_fees(D("0"), D("0")).ok
