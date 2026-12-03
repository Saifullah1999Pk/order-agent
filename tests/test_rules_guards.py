"""Input and state guards of the rules engine that no other test reached (found by a coverage run, 2026-12-01)."""

from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.model.brief import WantedLine
from order_agent.model.rules import OVER_BUDGET_GOODBYE, OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal


def _confirmed(brief):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.confirm_order(D("1950"), 45).ok
    return s


@pytest.mark.parametrize("call, what", [
    (lambda s: s.add_item("raita", 1, D("150")), "the cart"),
    (lambda s: s.set_price("chicken biryani", D("800")), "prices"),
    (lambda s: s.set_fees(D("100"), None), "fees"),
    (lambda s: s.set_minimum_order(D("0")), "the minimum order"),
    (lambda s: s.confirm_order(D("1950"), 45), "the order"),
])
def test_nothing_changes_after_the_order_is_confirmed(brief, call, what):
    r = call(_confirmed(brief))
    assert not r.ok and r.message == f"Refused: the order is already confirmed; {what} can no longer change."


def test_a_confirmed_order_cannot_end_as_not_ordered(brief):
    r = _confirmed(brief).end("not_ordered", "changed my mind")
    assert not r.ok and "already confirmed" in r.message


def test_an_unknown_outcome_is_refused(brief):
    r = OrderSession(brief, NOW).end("maybe", "x")
    assert not r.ok and "outcome must be" in r.message


@pytest.mark.parametrize("quoted, minutes, words", [
    (D("0"), 45, "greater than zero"),
    (D("-5"), 45, "greater than zero"),
    (D("1950"), 0, "whole number of minutes"),
    (D("1950"), 45.5, "whole number of minutes"),
])
def test_bad_confirm_inputs_are_refused(brief, quoted, minutes, words):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.set_fees(D("150"), D("0")).ok
    r = s.confirm_order(quoted, minutes)
    assert not r.ok and words in r.message


def test_over_quantity_with_a_minimum_and_an_unpriced_item_asks_for_prices(brief):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken biryani", 2).ok  # no price yet
    assert s.set_minimum_order(D("2200")).ok
    r = s.add_item("chicken biryani", 1, D("900"))
    assert not r.ok and "an item has no price yet" in r.message


def test_with_no_substitutes_left_the_over_budget_refusal_offers_one_cheaper_ask_then_the_goodbye(make_brief):
    s = OrderSession(make_brief(wanted=[WantedLine(item="chicken biryani", quantity=2)]), NOW)
    r = s.add_item("chicken biryani", 2, D("1300"))
    assert not r.ok and "ask once for a cheaper price" in r.message and OVER_BUDGET_GOODBYE in r.message
