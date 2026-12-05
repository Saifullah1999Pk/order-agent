"""A brief's substitutes are in order of preference (scored run 8, 20261204-144942, sold_out_substitute).

Biryani was sold out; the restaurant offered karahi (the brief's first substitute) and said pulao was available. The
bot took pulao. Saif's call (2026-12-04, via the recommendation): the list is a preference order, and the code holds
the bot to it. A later substitute is allowed once the restaurant says the earlier one is unavailable, or the earlier
one was refused as over budget.
"""

from datetime import datetime

import pytest
from decimal import Decimal as D

from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)


def _sold_out(brief) -> OrderSession:
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("I'd like to order two chicken biryani, please.")
    s.hear("Chicken biryani is sold out today. Chicken pulao is available. There is a delivery fee of Rs 150, no tax, and no minimum order.")
    return s


def test_a_later_substitute_is_refused_while_the_first_may_be_available(brief):
    s = _sold_out(brief)
    r = s.add_item("chicken pulao", 2)
    assert not r.ok
    assert "prefers chicken karahi" in r.message and "2 chicken karahi" in r.message
    assert s.items == []


def test_the_first_substitute_is_always_allowed(brief):
    s = _sold_out(brief)
    assert s.add_item("chicken karahi", 2).ok


def test_a_later_substitute_is_allowed_once_the_first_is_said_unavailable(brief):
    s = _sold_out(brief)
    s.agent_said("Do you have chicken karahi?")
    s.hear("Sorry, chicken karahi is not available either.")
    assert s.add_item("chicken pulao", 2).ok


def test_a_later_substitute_is_allowed_once_the_first_is_over_budget(brief):
    s = _sold_out(brief)
    assert s.set_fees(D("150"), D("0")).ok
    s.agent_said("Could I have two chicken karahi instead? How much are they?")  # quantity said first (spec 008 FR-005)
    s.hear("Chicken karahi is Rs 1500 each.")
    assert not s.add_item("chicken karahi", 2, D("1500")).ok  # 3150 > 2500: refused as over budget
    assert s.add_item("chicken pulao", 2).ok


def test_a_session_that_does_not_listen_is_not_held_to_the_order(brief):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken pulao", 2).ok


# 2026-12-05 (demo-sheet check): "biryani is finished today. We have chicken karahi and chicken pulao." counted
# karahi as unavailable too (sold-out word and the dish in the same LINE), so pulao was taken before karahi.
# Whether an item is unavailable is judged within one sentence or clause, not the whole line.
@pytest.mark.parametrize("offer", [
    "Sorry sir, chicken biryani is finished today. We have chicken karahi and chicken pulao.",
    "Chicken biryani is sold out but chicken karahi and chicken pulao are available.",
    "Biryani is not available today; karahi and pulao are there.",
])
def test_an_offer_next_to_a_sold_out_item_is_not_itself_sold_out(brief, offer):
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("I'd like to order two chicken biryani, please.")
    s.hear(offer)
    r = s.add_item("chicken pulao", 2)
    assert not r.ok and "prefers chicken karahi" in r.message


def test_several_items_sold_out_in_one_sentence_are_all_unavailable(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("I'd like to order two chicken biryani, please.")
    s.hear("Sorry, we don't have biryani or karahi today, only pulao.")
    assert s.add_item("chicken pulao", 2).ok
