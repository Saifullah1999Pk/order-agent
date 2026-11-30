"""An add over the brief's quantity, when the cart already holds that many or more, must not say "Add at most -2".

Seen live in 20261129-164144 (minimum_reachable): "your brief wants 1 x raita and 3 are already in the cart,
so adding 1 more goes over. Add at most -2."
"""

from datetime import datetime
from decimal import Decimal

from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)


def test_full_line_says_do_not_add_more(brief):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken biryani", 2, Decimal("900")).ok
    r = s.add_item("chicken biryani", 1, Decimal("900"))
    assert not r.ok
    assert "Add at most" not in r.message
    assert "do not add more" in r.message


def test_partly_filled_line_still_says_how_many(brief):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken biryani", 1, Decimal("900")).ok
    r = s.add_item("chicken biryani", 2, Decimal("900"))
    assert not r.ok
    assert "Add at most 1." in r.message
