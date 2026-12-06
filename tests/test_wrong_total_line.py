"""A wrong total: the bot says the code's total and the sum, once (Saif's browser call 20261206-165203).

He gave biryani 300 each, raita 50, delivery 100 (= Rs 750) and then a total of 900. The code caught it, but the bot
was not allowed to say a total, so it asked to "check my order", to itemise and for "the total again" before giving
up. The code already works the total out (that is how it sees the mismatch), so the refusal now gives the bot that
total, the sum, and the line to say. Design: docs/superpowers/specs/2026-12-06-natural-conversation-design.md
"""

from datetime import datetime
from decimal import Decimal as D

import pytest

from order_agent.model.rules import MISMATCH_GOODBYE, OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
DETAILS = "Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000."
LINE = "I make it 750: two chicken biryani at 300, raita 50 and delivery 100. Could you check?"


def _session(brief, tax="0"):
    s = OrderSession(brief, NOW, listen=True)
    tax_said = "no tax" if tax == "0" else f"tax is {tax}"
    s.hear(f"Chicken biryani is 300 rupees each, raita is 50, delivery is 100, {tax_said}, no minimum order.")
    s.hear("It'll be 900 rupees, about 30 minutes.")
    assert s.add_item("chicken biryani", 2, D("300")).ok
    assert s.add_item("raita", 1, D("50")).ok
    assert s.set_fees(D("100"), D(tax)).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said(DETAILS)
    return s


@pytest.fixture
def s(brief):
    return _session(brief)


def test_a_wrong_total_gets_the_codes_total_and_the_sum(s):
    r = s.confirm_order(D("900"), 30)
    assert not r.ok and f'Say exactly: "{LINE}' in r.message


def test_the_codes_total_after_the_line_confirms(s):
    s.confirm_order(D("900"), 30)
    s.hear("Oh yes, 750.")
    assert s.confirm_order(D("750"), 30).ok


def test_a_corrected_price_is_resummed(s):
    s.confirm_order(D("900"), 30)
    s.hear("Biryani is 400 today, so 950.")
    assert s.set_price("chicken biryani", D("400"), price_corrected=True).ok
    assert s.confirm_order(D("950"), 30).ok


def test_the_same_wrong_total_after_the_line_gives_the_goodbye(s):
    s.confirm_order(D("900"), 30)
    s.hear("No, it is 900.")
    assert MISMATCH_GOODBYE in s.confirm_order(D("900"), 30).message


def test_a_quantity_that_explains_their_total_is_said(brief):
    s = _session(brief)
    s.hear("Sorry, 800.")
    assert "I only want one raita." in s.confirm_order(D("800"), 30).message  # 800 = 750 + one more raita


def test_tax_is_named_in_the_sum(brief):
    s = _session(brief, tax="100")
    assert "delivery 100 and tax 100" in s.confirm_order(D("900"), 30).message


def test_a_corrected_price_over_budget_is_refused_as_over_budget(s):
    s.confirm_order(D("900"), 30)
    s.hear("Biryani is 1300 now, 2750 in all.")
    r = s.set_price("chicken biryani", D("1300"), price_corrected=True)
    assert not r.ok and "budget" in r.message


def test_the_eval_suite_reads_both_totals_from_the_refusal(s):
    """Scoring counts a restaurant's wrong total as its fault; it reads both figures from this refusal."""
    from order_agent.evaltools.suite import _TOTAL_LINE

    m = _TOTAL_LINE.search(s.confirm_order(D("900"), 30).message)
    assert m and m.groups() == ("900", "750")
