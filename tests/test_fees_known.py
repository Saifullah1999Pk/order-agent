"""Spec 005: the fee, tax and minimum order must be known before confirm_order; set_minimum_order(0) = none."""

from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.controller.toolspecs import TOOL_SPECS
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal


@pytest.fixture
def s(brief):
    s = OrderSession(brief, NOW, listen=True)  # a live-call rule, on when the controller listens
    s.hear("Delivery fee is Rs 150, no tax, no minimum order. That's Rs 2100 in total. Delivery takes 45 minutes.")
    return s


def test_rule_is_off_for_a_bare_session(brief):
    bare = OrderSession(brief, NOW)
    assert bare.add_item("chicken biryani", 2).ok
    assert bare.confirm_order(D("2100"), 45).ok


def _cart(s):
    assert s.add_item("chicken biryani", 2).ok


def test_confirm_refused_until_fee_tax_and_minimum_known(s):
    """Replay of 20261128-235738 minimum_reachable attempt 1: confirmed Rs 2100 having asked nothing."""
    _cart(s)
    r = s.confirm_order(D("2100"), 45, [("chicken biryani", 2)])
    assert not r.ok
    assert "delivery fee, tax and minimum order" in r.message
    assert "in one question" in r.message
    assert s.state == "open"


def test_refusal_names_only_what_is_missing(s):
    _cart(s)
    assert s.set_fees(D("150"), D("0")).ok
    r = s.confirm_order(D("2100"), 45)
    assert not r.ok
    assert "minimum order" in r.message and "delivery fee" not in r.message.split("Refused:")[1].split(".")[0]


def test_confirm_ok_once_all_known(s):
    _cart(s)
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")  # spec 006: the agent gave its address and number
    assert s.confirm_order(D("2100"), 45, [("chicken biryani", 2)]).ok


def test_set_minimum_zero_means_none(s):
    r = s.set_minimum_order(D("0"))
    assert r.ok
    assert "no minimum order" in r.message.lower()
    assert s.minimum_order_pkr is None


def test_zero_after_a_stated_minimum_is_refused(s):
    s.hear("Our minimum order is Rs 2200. Delivery takes 45 minutes.")
    assert s.set_minimum_order(D("2200")).ok
    r = s.set_minimum_order(D("0"))
    assert not r.ok
    assert "already said the minimum order is 2200" in r.message
    assert s.minimum_order_pkr == D("2200")


def test_negative_minimum_still_refused(s):
    assert not s.set_minimum_order(D("-1")).ok


def test_minimum_is_grounded_when_listening(brief):
    s = OrderSession(brief, NOW, listen=True)
    r = s.set_minimum_order(D("2200"))
    assert not r.ok and "has not said 2200" in r.message
    s.hear("Our minimum order is Rs 2200 on the food. Delivery takes 45 minutes.")
    assert s.set_minimum_order(D("2200")).ok
    assert s.set_minimum_order(D("0")).ok is False  # a stated minimum cannot become none


def test_tool_text_says_zero_only_when_none():
    spec = next(t for t in TOOL_SPECS if t.name == "set_minimum_order")
    assert "Use 0 only if the restaurant clearly said there is no minimum" in spec.properties["minimum_pkr"]["description"]


def test_prompt_says_record_no_minimum(brief):
    from order_agent.controller.prompt import build_system_prompt

    assert "record no minimum with set_minimum_order 0" in build_system_prompt(brief)
