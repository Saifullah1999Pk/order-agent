"""The restaurant's total is compared only with a cart that holds the whole order (Saif's call 20261214-163124: told
"The total will be 2500", the agent had added one of its two dishes, was warned that its order came to 1050, and read
its order out again for nothing; 073014 and 073228 did the same)."""

from datetime import datetime
from decimal import Decimal

from order_agent.model.planning import PlanLine
from order_agent.model.rules import OrderSession


def _planned(make_brief) -> OrderSession:
    s = OrderSession(make_brief(wanted=[], goal="Dinner for 2, something spicy", budget_pkr=Decimal(3000)),
                     datetime(2026, 12, 14, 16, 31), listen=True)
    s.agent_said("What do you have that is spicy for dinner, and what are the prices?")
    s.hear("Chicken tikka for 650 rupees, malai boti for 790 rupees and half chicken karahi for 1450 rupees.")
    s.hear("And the delivery fee is 150 rupees, the tax is 250 rupees and the minimum is 1,000 rupees.")
    assert s.set_fees(Decimal(150), Decimal(250)).ok and s.set_minimum_order(Decimal(1000)).ok
    assert s.plan_order([PlanLine("chicken tikka", 1, Decimal(650)), PlanLine("half chicken karahi", 1, Decimal(1450))]).ok
    s.agent_said("I'll have one chicken tikka and one half chicken karahi.")
    return s


def test_the_right_total_is_not_questioned_while_dishes_are_still_being_added(make_brief):
    s = _planned(make_brief)
    s.hear("Sure we can do that. The total will be 2500 rupees and the delivery time will be 45 minutes.")
    first = s.add_item("chicken tikka", 1, Decimal(650))
    second = s.add_item("half chicken karahi", 1, Decimal(1450))
    assert first.ok and "check the total" not in first.message
    assert second.ok and "check the total" not in second.message


def test_a_wrong_total_is_still_questioned_once_the_order_is_complete(make_brief):
    s = _planned(make_brief)
    s.hear("Sure we can do that. The total will be 2700 rupees and the delivery time will be 45 minutes.")
    first = s.add_item("chicken tikka", 1, Decimal(650))
    second = s.add_item("half chicken karahi", 1, Decimal(1450))
    assert "check the total" not in first.message
    assert "The restaurant said Rs 2700, but your order comes to 2500 PKR" in second.message
