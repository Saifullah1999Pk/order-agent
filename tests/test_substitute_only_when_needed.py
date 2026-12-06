"""A substitute only when the brief's item cannot be had (2026-12-06).

Brief substitutes are "if unavailable". Live test from Saif's browser call: he opened with "you can have chicken karahi
for 1400 and chicken pulao for 400"; the bot added 2 x chicken karahi, and the refusal it got even told it to ask for
karahi. Scored run 13 terse_staff: after a bare "no", the bot asked "Do you have chicken karahi instead?". A substitute
is now refused until the restaurant has said the brief's item is unavailable, or a tool has refused the order as over
budget (then the substitutes are the way out, spec 003).
"""

from datetime import datetime
from decimal import Decimal as D

from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)


def _session(brief, line):
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("Hello, I would like to place a delivery order, please.")
    s.hear(line)
    return s


def test_a_substitute_the_restaurant_merely_mentions_is_refused(brief):
    s = _session(brief, "Sure, you can have chicken karahi for 1400 and chicken pulao for 400.")
    r = s.add_item("chicken karahi", 2, D("1400"))
    assert not r.ok
    assert "has not said chicken biryani is unavailable" in r.message
    assert "Ask for 2 x chicken biryani" in r.message
    assert "you would like 2 x chicken karahi" not in r.message  # the old refusal steered to the substitute
    # Live 2026-12-06: with only "Ask for 2 x chicken biryani" the bot asked "Do you have chicken biryani?" and still
    # never gave its order; until it has, the refusal carries the whole order line.
    assert 'say exactly "I\'d like two chicken biryani and one raita for delivery, please.", once.' in r.message


def test_a_bare_no_is_not_unavailability(brief):
    s = _session(brief, "no")
    assert not s.add_item("chicken karahi", 2).ok


def test_a_substitute_is_allowed_once_the_item_is_sold_out(brief):
    s = _session(brief, "Sorry, chicken biryani is sold out today. Would you like chicken karahi?")
    assert s.add_item("chicken karahi", 2).ok


def test_a_substitute_is_allowed_after_an_over_budget_refusal(brief):
    s = _session(brief, "Chicken biryani is 1300 each, chicken karahi is 1000. Delivery fee 150, no tax, no minimum.")
    s.agent_said("I'd like two chicken biryani and one raita for delivery, please.")
    assert s.set_fees(D("150"), D("0")).ok
    r = s.add_item("chicken biryani", 2, D("1300"))
    assert not r.ok and "budget" in r.message  # 2600 + 150 is over 2500: the substitutes are the way out
    assert s.add_item("chicken karahi", 2, D("1000")).ok
